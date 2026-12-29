"""The lead's poll of the session store's answers (docs/lead.md, "Answers to
requests").

A ghost, or the lead, asks a person something through the session store
(docs/sessions.md, "Requests"); the store records the first answer and
signs it. Nothing in the store executes. An answer reaches work only here:
the lead reads the answers of its own business from the store's writers'
port (`GET /v1/resolutions`, with the lead's writer token) and, for an
answer that says to carry on, hands the account broker a start request like
any other. The tick decides it by policy.yml, exactly as it decides a
request the owner made in chat.

For every answer, whatever its kind:

  1. a copy goes into the lead's log (`event: resolution`: the signed
     resolution, its signature, the note and what the store said of the
     request). The store holds answers first-hand and cannot rebuild them
     from any ledger; this is the second copy.
  2. what came of it goes into the log too (`event: answer`):
       filed      a start request was left with the broker (`queued`, or
                  `known` when it was left before);
       nothing    the answer starts nothing: `decline`, `owner_does_it`, or
                  a request that did not ask for follow-up work;
       too_old    on a fresh start (no cursor), an answer older than a day:
                  copied, not filed (it was answered before this lead
                  could read it, and its moment has passed);
       unfiled    no repository could be told for it;
       not_taken  the broker refused its shape (400, 413): asking again
                  would change nothing;
       not_ours   another business's answer, or one this code cannot read.

Only `choose` and `alternative` answers to a request with `continue: true`
file anything. The start request's id comes from the answer (tenant,
request id and version), so a second poll of the same answer, a restart, a
lost cursor or a lost log can never file it twice: the broker takes an id
once, and the tick answers an id already in its Lead ledger as recorded.

The cursor (`next` of the last page done) is a small file beside the log,
written after every answer. With no cursor the poll begins at 0, so the
log gets a copy of every answer the store holds; answers already in the
log are not copied or filed again, and ones older than a day are copied
but not filed.

Nothing here verifies the signature: the image is the standard library
only. The resolution and its signature travel unchanged in the start
request, so a check later on (start_check, against a key pinned in the
control repository) can.

Standard library only. The planner, policy.py and start_check.py never
import this module (tests/test_sessions_boundary.py).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# What may follow an answer, and what is never anything but the owner's.
FOLLOWS = ("choose", "alternative")
RESERVED = ("money", "arming", "funds", "legal", "secret", "send_as_person")
# The kind of a follow-up whose fields the lead cannot take from its own
# records (policy.yml lists it in always_ask: a person labels it to start).
FOLLOW_UP_KIND = "follow-up"
PROVENANCE_OWNER, PROVENANCE_MEMBER = "request_answer_owner", "request_answer_member"
# On a fresh start (no cursor), answers older than this are copied, not filed.
FRESH_START_SECONDS = 86400
POLL_SECONDS = 15.0
MAX_BACKOFF_SECONDS = 300.0
PAGE = 50
MAX_PAGE_BYTES = 2 * 1024 * 1024
MIN_TITLE, MAX_TITLE, MAX_BODY, MAX_QUOTE, MAX_SIZE = 8, 120, 8000, 500, 100000

_REQ_RE = re.compile(r"req_[0-9a-hjkmnp-tv-z]{26}")
_SHORT_RE = re.compile(r"Q-[1-9][0-9]{0,8}")
_GS_RE = re.compile(r"GS-[1-9][0-9]{0,8}")
_SES_RE = re.compile(r"ses_[0-9a-hjkmnp-tv-z]{26}")
_OPTION_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
_ISSUE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/([A-Za-z0-9._-]{1,100})#[1-9][0-9]{0,8}")
_LEAD_ANCHOR_RE = re.compile(r"lead:([0-9a-f]{32})")
_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_CATEGORY_RE = re.compile(r"[a-z][a-z_]{0,30}")


def one_line(text, limit: int) -> str:
    return " ".join(_CONTROL_RE.sub(" ", str(text)).split())[:limit]


def utc(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def when(value) -> float | None:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        return None
    return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


def start_request_id(tenant: str, request_id: str, version: int) -> str:
    """The follow-up's request id: the same answer is always the same id."""
    return hashlib.sha256(f"lead.answer.v1|{tenant}|{request_id}|{version}".encode("ascii")).hexdigest()[:32]


def answer_intake_id(tenant: str, request_id: str) -> str:
    """What stands in for the owner's message: the request answered."""
    return hashlib.sha256(f"lead.answer.intake.v1|{tenant}|{request_id}".encode("ascii")).hexdigest()[:32]


def _whole(value, low: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


class Cursor:
    """`next` of the last page done, in a file of its own (written whole and
    then renamed, so a crash leaves the old value or the new one)."""

    def __init__(self, path: str):
        self.path = path
        self.fresh = False
        self.after = self._load()

    def _load(self) -> int:
        try:
            with open(self.path, encoding="ascii") as handle:
                data = json.loads(handle.read(4096))
        except FileNotFoundError:
            self.fresh = True
            return 0
        except (OSError, ValueError, UnicodeDecodeError):
            self.fresh = True  # unreadable: begin again; the log keeps it from filing twice
            return 0
        after = data.get("after") if isinstance(data, dict) else None
        if not _whole(after):
            self.fresh = True
            return 0
        return after

    def save(self, after: int) -> None:
        temp = self.path + ".tmp"
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            out.write(json.dumps({"schema": 1, "after": int(after)}, separators=(",", ":")) + "\n")
        os.replace(temp, self.path)
        self.after = after


class Retry(Exception):
    """The broker did not answer the way it does when it took or refused a
    request: try the same answer again later."""


class Answers:
    # The lead's wake from the store (storewake.StoreWake), when it has one.
    wake = None
    # The founders' answers to the lead's questions about tracker items
    # (asking.Asking.follow), when the lead asks them.
    questions = None

    """The poll. `poll` reads one page and handles each answer on it in
    order; `run` polls until `stop`, backing off while the store or the
    broker is away. Nothing here is ever waited on by an intake."""

    def __init__(self, settings, log, leave, read_token, redact, opener, clock=time.time):
        self.settings, self.log, self.leave, self.read_token, self.redact, self.opener, self.clock = (
            settings, log, leave, read_token, redact, opener, clock)
        self.cursor = Cursor(settings.resolutions_cursor_path)
        # On a fresh start, what was answered before this moment is copied,
        # not filed.
        self.fresh_before = self.clock() - FRESH_START_SECONDS if self.cursor.fresh else None
        self.copied: set = set()
        self.done: set = set()
        self.records: dict = {}
        self._read_log()

    @property
    def enabled(self) -> bool:
        return bool(self.settings.sessions_url)

    # -- what the log already holds ------------------------------------------
    def _read_log(self) -> None:
        """The answers already copied and handled, and the lead's own start
        requests (from its `outcome` lines), from the log."""
        try:
            with open(self.settings.log_path, encoding="ascii") as handle:
                lines = handle.readlines()
        except (OSError, UnicodeDecodeError):
            return
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            event = entry.get("event")
            key = (entry.get("request"), entry.get("version"))
            if event == "resolution" and isinstance(key[0], str):
                self.copied.add(key)
            elif event == "answer" and isinstance(key[0], str):
                self.done.add(key)
            elif event == "outcome" and entry.get("outcome") in ("starting", "proposing"):
                record = _record(entry)
                if record:
                    self.records[entry["request_id"]] = record

    def record_of(self, request_id: str) -> dict | None:
        """The lead's own start request with this id, from its log. Read
        again on a miss: the request may be newer than the last reading."""
        if request_id not in self.records:
            self._read_log()
        return self.records.get(request_id)

    # -- the poll ------------------------------------------------------------
    def fetch(self, after: int) -> dict | None:
        token = self.read_token()
        if not token:
            self.log.say(event="resolutions", result="no_token")
            return None
        request = urllib.request.Request(f"{self.settings.sessions_url}/v1/resolutions?after={int(after)}&limit={PAGE}", method="GET",
                                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"})
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(MAX_PAGE_BYTES + 1)
        except urllib.error.HTTPError as error:
            with error:
                self.log.say(event="resolutions", result="kept", status=error.code)
            return None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
            self.log.say(event="resolutions", result="kept", status=0, reason=type(error).__name__)
            return None
        if status != 200 or len(raw) > MAX_PAGE_BYTES:
            self.log.say(event="resolutions", result="kept", status=status)
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        items = data.get("resolutions") if isinstance(data, dict) else None
        if not isinstance(items, list) or not _whole(data.get("next")):
            self.log.say(event="resolutions", result="kept", reason="not_a_page")
            return None
        return data

    def poll(self) -> str:
        """One page: `empty`, `more` (a full page: there may be more),
        `done`, or `kept` (the store or the broker is away; try again)."""
        after = self.cursor.after
        data = self.fetch(after)
        if data is None:
            return "kept"
        items = data["resolutions"]
        if not items:
            return "empty"
        for item in items:
            seq = item.get("tenant_seq") if isinstance(item, dict) else None
            if not _whole(seq, 1) or seq <= after:
                self.log.say(event="resolutions", result="skipped", reason="sequence")
                continue
            try:
                self.handle(item)
            except Retry as why:
                self.log.say(event="resolutions", result="kept", reason=self.log.word(why.args[0] if why.args else ""), tenant_seq=seq)
                return "kept"
            self.cursor.save(seq)
            after = seq
        return "more" if len(items) >= PAGE else "done"

    def run(self, stop: threading.Event) -> None:
        delay = 0.0
        while not stop.is_set():
            try:
                result = self.poll()
            except Exception as error:  # noqa: BLE001  (the poll must never stop the lead)
                self.log.say(event="resolutions", result="error", reason=type(error).__name__)
                result = "kept"
            if result == "more":
                delay = 0.0
                continue
            if result == "kept":
                delay = min(max(delay * 2, 2.0), MAX_BACKOFF_SECONDS)
                stop.wait(delay)
            else:
                delay = 0.0
                # Woken by an answer in the store (storewake.py), else the clock.
                self.wake.wait("answers", stop, POLL_SECONDS) if self.wake is not None else stop.wait(POLL_SECONDS)

    # -- one answer ----------------------------------------------------------
    def handle(self, item: dict) -> None:
        resolution, request = item.get("resolution"), item.get("request")
        resolution = resolution if isinstance(resolution, dict) else {}
        request = request if isinstance(request, dict) else {}
        request_id, version = resolution.get("request_id"), resolution.get("version")
        key = (request_id if isinstance(request_id, str) and _REQ_RE.fullmatch(request_id) else None, version if _whole(version, 1) else None)
        now = utc(self.clock())
        if key[0] is None or key[1] is None:
            self.log.say(event="resolutions", result="unreadable", tenant_seq=item.get("tenant_seq"))
            key = (f"seq:{item.get('tenant_seq')}", 0)
        if key not in self.copied:
            # The second copy: whatever it is, before anything is decided.
            self.log.append(event="resolution", time=now, request=key[0], version=key[1], tenant_seq=item.get("tenant_seq"),
                            resolution=item.get("resolution"), sig=item.get("sig"), note=item.get("note"), about=request)
            self.copied.add(key)
        if key in self.done:
            return
        outcome, why, start = self.follow_up(item, resolution, request)
        status = None
        if start is not None:
            status = self.leave(start)
            if status in ("queued", "known"):
                outcome, why = "filed", status
            elif status in ("not_taken", "too_large"):
                outcome, why = "not_taken", status
            else:
                raise Retry(status)
        entry = {"event": "answer", "time": now, "request": key[0], "version": key[1], "short_id": resolution.get("short_id"),
                 "tenant_seq": item.get("tenant_seq"), "outcome": outcome, "why": why}
        if start is not None:
            entry.update(start_request=start["request_id"], repo=start["repo"], kind=start["kind"], provenance=start["source"]["provenance"],
                         broker=status)
        self.log.append(**entry)
        self.log.say(event="answer", outcome=outcome, why=why, short_id=self.log.word(resolution.get("short_id"), 12),
                     start_request=start["request_id"] if start else None)
        self.done.add(key)

    def follow_up(self, item: dict, resolution: dict, request: dict) -> tuple:
        """(outcome, why, the start request or None) for one answer."""
        business = self.settings.business
        if resolution.get("tenant") != business:
            return "not_ours", "other_tenant", None
        short_id, kind, role = resolution.get("short_id"), resolution.get("option_kind"), resolution.get("role")
        request_id, version, choice = resolution.get("request_id"), resolution.get("version"), resolution.get("choice")
        if (not isinstance(short_id, str) or not _SHORT_RE.fullmatch(short_id) or not isinstance(request_id, str) or not _REQ_RE.fullmatch(request_id)
                or not _whole(version, 1) or not isinstance(choice, str) or not _OPTION_RE.fullmatch(choice) or role not in ("owner", "member")
                or not isinstance(item.get("sig"), str)):
            return "not_ours", "unreadable", None
        if isinstance(request.get("ticket"), dict):
            # A founder's answer to the lead's question about a tracker item
            # (asking.py; docs/lead.md, "Questions for the founders"): a request
            # of its own kind, whatever was chosen; the tick decides what it does.
            if self.questions is None:
                return "nothing", "no_questions", None
            if self.fresh_before is not None and (when(resolution.get("answered_at")) or 0) < self.fresh_before:
                return "too_old", "answered_before_this_lead_read_answers", None
            return self.questions(item, resolution, request, {"request_id": start_request_id(business, request_id, version),
                                                              "intake_id": answer_intake_id(business, request_id)})
        if kind not in FOLLOWS:
            return "nothing", (str(kind)[:20] if isinstance(kind, str) else "unreadable"), None
        if request.get("continue") is not True:
            return "nothing", "no_follow_up", None
        answered = when(resolution.get("answered_at"))
        if answered is None:
            return "not_ours", "unreadable", None
        if self.fresh_before is not None and answered < self.fresh_before:
            return "too_old", "answered_before_this_lead_read_answers", None

        category = request.get("category") if isinstance(request.get("category"), str) and _CATEGORY_RE.fullmatch(request.get("category")) else "unknown"
        label = request.get("choice_label")
        label = one_line(self.redact(label), 200) if isinstance(label, str) and label.strip() else choice
        quote = one_line(f"{short_id}: {label}", MAX_QUOTE)
        anchor = request.get("anchor") if isinstance(request.get("anchor"), str) else ""
        issue = request.get("issue") if isinstance(request.get("issue"), str) else ""
        found = _LEAD_ANCHOR_RE.fullmatch(anchor)
        record = self.record_of(found.group(1)) if found else None
        if record is not None:
            fields = {"kind": record["kind"], "repo": record["repo"], "paths": list(record["paths"]), "size": record["size"],
                      "agreement": record["agreement"]}
            what, about = f"the lead's request {found.group(1)}: {record['title']}", record["title"]
        else:
            match = _ISSUE_RE.fullmatch(issue)
            if match is None or match.group(1) in (".", ".."):
                return "unfiled", "no_repository", None
            fields = {"kind": FOLLOW_UP_KIND, "repo": match.group(1), "paths": [], "size": int(self.settings.max_changed_lines), "agreement": "agreed"}
            what, about = issue, issue
        if category in RESERVED or category == "unknown":
            # A reserved request is the owner's alone and never approves the
            # act itself; what follows it is a person's to start.
            fields["kind"] = FOLLOW_UP_KIND
        title = one_line(f"{quote} ({one_line(about, 100)})", MAX_TITLE)
        if len(title) < MIN_TITLE:
            title = one_line(f"Follow-up: {title}", MAX_TITLE)
        note = item.get("note")
        note = one_line(self.redact(note), 500) if isinstance(note, str) and note.strip() else ""
        start = {
            "request_id": start_request_id(business, request_id, version), "business": business, "kind": fields["kind"], "repo": fields["repo"],
            "title": title, "body": self.body(what, quote, resolution, request, category, label, note, fields), "paths": fields["paths"],
            "size": max(1, min(int(fields["size"]), MAX_SIZE)),
            "source": {"intake_id": answer_intake_id(business, request_id), "provenance": PROVENANCE_OWNER if role == "owner" else PROVENANCE_MEMBER,
                       "quote": quote},
            "agreement": fields["agreement"], "decided_at": utc(answered),
            "resolution": item["resolution"], "sig": item["sig"],
        }
        return "filed", "", start

    @staticmethod
    def body(what: str, quote: str, resolution: dict, request: dict, category: str, label: str, note: str, fields: dict) -> str:
        """The issue's brief, in fixed parts, from the store's fields. The
        tick neutralises it again and adds the footer."""
        session = request.get("short_session") if isinstance(request.get("short_session"), str) and _GS_RE.fullmatch(request["short_session"]) else ""
        session_id = (resolution.get("event") or {}).get("session_id") if isinstance(resolution.get("event"), dict) else None
        session_id = session_id if isinstance(session_id, str) and _SES_RE.fullmatch(session_id) else ""
        seq = (resolution.get("event") or {}).get("seq") if isinstance(resolution.get("event"), dict) else None
        who = "the owner" if resolution.get("role") == "owner" else "a member"
        via = one_line(resolution.get("via") or "", 20)
        relayed = ", relayed by the messenger bridge" if resolution.get("relayed_by") else ""
        paths = ", ".join(f"`{path}`" for path in fields["paths"])
        parts = [
            "## Goal", f"Carry on with {one_line(what, 300)}, the way the answer to {resolution['short_id']} says: {label}.", "",
            "## The answer",
            f"- Request: {resolution['short_id']} ({resolution['request_id']}), version {resolution['version']}, category `{category}`.",
            f"- Chosen: `{resolution['choice']}` ({resolution['option_kind']}): {label}.",
            f"- Answered by {who}" + (f" on the {via}" if via else "") + f" at {resolution.get('answered_at')}{relayed}.",
        ]
        if note:
            parts.append(f"- Their note: {note}")
        if session:
            parts.append(f"- Session: {session}" + (f" ({session_id}, event {seq})" if session_id and _whole(seq, 1) else "") + ".")
        parts += [
            "- The session store signed this answer; the resolution and its signature travel with this request.", "",
            "## Boundaries",
            f"This change may touch only: {paths}." if paths else "No paths are declared: a person decides what it may touch.", "",
            "## Size", f"About {int(fields['size'])} changed lines.",
        ]
        return "\n".join(parts)[:MAX_BODY]


def _record(entry: dict) -> dict | None:
    """A start request of the lead's own, from its `outcome` line, when the
    line has every field a follow-up reuses (lines written before the
    follow-ups existed have no `size` and no `title`)."""
    request_id, kind, repo, paths, size, title, agreement = (entry.get(k) for k in ("request_id", "kind", "repo", "paths", "size", "title", "agreement"))
    if (not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id) or not isinstance(kind, str) or not isinstance(repo, str)
            or not isinstance(paths, list) or not all(isinstance(p, str) for p in paths) or not _whole(size, 1) or not isinstance(title, str)
            or not title.strip() or agreement not in ("agreed", "split", "one-reading")):
        return None
    return {"kind": kind, "repo": repo, "paths": paths, "size": size, "title": one_line(title, MAX_TITLE), "agreement": agreement}
