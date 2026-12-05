"""VECTOR's desk started and stopped from the app (docs/desk.md, "Start and
stop from the app"), for the account broker.

An owner asks the session store (`POST /v1/t/{t}/desk/requests`, their own
sign-in); the store keeps the request and signs its record. This takes the
queued requests as the relay (`GET /v1/desk/requests` on the writers' port)
for each business whose events configuration says `desk_starter: true`, and:

  * `start`: dispatches the business's desk workflow on its control
    repository's default branch with its events App (the tick keeper's token:
    that repository alone, `actions: write`), naming the request:
    `{"date", "request": <the record, canonical JSON in base64url>,
    "request_sig"}`. The run's prepare job accepts a dispatch by an App only
    with such a record of an owner's; its ticket job's ticket comes only if
    this broker dispatched that very request, once (`consume`), within its
    ten minutes. Nothing else can start a desk this way: a person in
    allowed_actors starts it as before.
  * `stop`: when a desk of the business is running (its supervisor asked
    within LIVE_DESK_SECONDS), the desk is told on its session grant
    (`GET /v1/session/desk/stop`) and ends its call as at its end; it says so
    (`POST /v1/session/desk/stopping`), and the request is done. No desk
    running: the request is refused, in those words.

Each request's outcome goes back to the store (`POST /v1/desk/requests/{id}/
state`): `carried` with what was done, then `done` or `refused`. A record
whose terms are not an owner's start or stop for this business is refused,
never carried out. Every step is one log line; never a token, a JWT or the
record's signature in a line.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time

from tickkeeper import Keep, TickKeeper

DESK_WORKFLOW = "desk.yml"
POLL_SECONDS = 15
LIVE_DESK_SECONDS = 60          # a desk asks for its stop every 15 s: quieter than this is not running
START_SECONDS = 600             # the store's LIVE_SECONDS: a dispatched start's ticket is good this long
STORE_SECONDS = 10.0
_REQUEST_RE = re.compile(r"dsr_[0-9a-f]{24}")


def app_line(business: str, why: str) -> str:
    """Why the lab can't start the desk, in the words the app shows, with the
    owner's one step: never a silent failure. `why` is the tick keeper's word
    for the events App's token, or `forbidden` for a dispatch GitHub refused
    for want of a permission."""
    connect = f"bromigos connect github --company {business} --events"
    if why in ("not_granted", "forbidden"):
        return f"The events App needs Actions write: run {connect} and approve its new permissions."
    if why in ("no_app", "app_files", "app_key"):
        return f"This company has no events App in the lab yet: run {connect}."
    if why == "not_installed":
        return f"The events App isn't installed on the control repository: run {connect}."
    if why == "rate_limited":
        return "GitHub is limiting the lab's calls just now: try again in a few minutes."
    return "GitHub didn't take the desk's start. Try again in a few minutes."
_DATE_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")


def canonical(value) -> bytes:
    """The store's canonical JSON (sorted keys, no spaces, ASCII)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def encode_record(record: dict) -> str:
    return base64.urlsafe_b64encode(canonical(record)).decode("ascii").rstrip("=")


def terms(record, business: str, action: str, request_id: str) -> str | None:
    """None when `record` is an owner's `action` of this business under this
    id, else why not."""
    if not isinstance(record, dict) or record.get("v") != 1:
        return "record"
    if record.get("tenant") != business:
        return "another_business"
    if record.get("action") != action or record.get("request_id") != request_id:
        return "another_request"
    if record.get("role") != "owner" or not isinstance(record.get("given_by"), str) or not record["given_by"]:
        return "not_an_owner"
    if "date" in record and not (isinstance(record["date"], str) and _DATE_RE.fullmatch(record["date"])):
        return "date"
    return None


class DeskStarter(TickKeeper):
    """One thread for every business whose starter is on. `relay` is the
    broker's SessionsRelay (the store's writers' port, its relay token)."""

    def __init__(self, repos: dict, app_dir: str, relay, log, send=None, clock=time.time, sleep=None, jwt=None):
        kwargs = {"send": send} if send is not None else {}
        super().__init__(repos, app_dir, log, clock=clock, sleep=sleep, jwt=jwt, **kwargs)
        self.relay = relay
        self.lock = threading.Lock()
        self.started: dict = {}        # request id -> (business, until)
        self.stops: dict = {}          # business -> request id told to its desk
        self.seen: dict = {}           # business -> when its desk last asked

    # ---- the loop

    def start(self) -> threading.Thread | None:
        if not self.repos:
            return None
        thread = threading.Thread(target=self.run, name="desk-starter", daemon=True)
        thread.start()
        self.log(event="desk_starter", result="on", businesses=sorted(self.repos))
        return thread

    def run(self) -> None:
        while True:
            for business in sorted(self.repos):
                try:
                    self.once(business)
                except Exception as error:  # noqa: BLE001 - one bad pass is a log line; the next tries again
                    self.log(event="desk_starter", result="failed", business=business, reason=type(error).__name__[:40])
            self._sleep(POLL_SECONDS)

    def once(self, business: str) -> list:
        """One pass for one business: each request's outcome, as words."""
        status, answer = self._store("GET", "/v1/desk/requests", business)
        if status != 200 or not isinstance(answer, dict):
            return []
        out = []
        for request in (answer.get("requests") or [])[:5]:
            out.append(self._carry(business, request))
        return out

    # ---- one request

    def _carry(self, business: str, request) -> str:
        rid = request.get("request_id") if isinstance(request, dict) else None
        if not isinstance(rid, str) or not _REQUEST_RE.fullmatch(rid):
            return "unreadable"
        action, record, sig = request.get("action"), request.get("record"), request.get("sig")
        why = terms(record, business, action, rid) if action in ("start", "stop") else "action"
        if why is None and not (isinstance(sig, str) and sig.startswith("ed25519:") and len(sig) <= 200):
            why = "signature"
        if why is not None:
            self._say(business, rid, "refused", "The request wasn't an owner's start or stop of this company's desk.")
            self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason=why)
            return "refused"
        if action == "stop":
            return self._stop(business, rid)
        return self._start(business, rid, record, sig)

    def _start(self, business: str, rid: str, record: dict, sig: str) -> str:
        now = self.clock()
        keep = self.keep[business]
        token, why = self._token(business, keep, now)
        if not token:
            self._say(business, rid, "refused", app_line(business, why))
            self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason=why)
            return "refused"
        repo, branch = self.repos[business]
        inputs = {"date": record.get("date") or "", "request": encode_record(record), "request_sig": sig}
        body = json.dumps({"ref": branch, "inputs": inputs}, separators=(",", ":")).encode()
        with self.lock:
            self.started[rid] = (business, now + START_SECONDS)
        status, headers, _raw = self._call(keep, "POST", f"/repos/{repo}/actions/workflows/{DESK_WORKFLOW}/dispatches", token, now, body)
        if status not in (200, 204):
            with self.lock:
                self.started.pop(rid, None)
            word, _more = self._refused(keep, "dispatch", status, headers, now)
            # 403 without a rate limit: the installation lacks Actions write (an App made from the old manifest)
            self._say(business, rid, "refused", app_line(business, word))
            self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason=word, status=status)
            return "refused"
        self._say(business, rid, "carried", "Asked GitHub to start VECTOR's desk: its machine is up in a few minutes.")
        self.log(event="desk_starter", result="dispatched", business=business, request_id=rid)
        return "dispatched"

    def _stop(self, business: str, rid: str) -> str:
        now = self.clock()
        with self.lock:
            running = now - self.seen.get(business, -1e12) <= LIVE_DESK_SECONDS
            if running:
                self.stops[business] = rid
        if not running:
            self._say(business, rid, "refused", "VECTOR's desk isn't running: there is nothing to stop.")
            self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason="no_desk")
            return "refused"
        self._say(business, rid, "carried", "Told VECTOR's desk to end the call.")
        self.log(event="desk_starter", result="told_the_desk", business=business, request_id=rid)
        return "told"

    # ---- the desk and the ticket

    def desk_asks(self, business: str) -> str | None:
        """The running desk asks whether to stop (its session grant): the
        request id when it is to, else None. Its asking is its being alive."""
        with self.lock:
            self.seen[business] = self.clock()
            return self.stops.get(business)

    def desk_stopping(self, business: str, rid: str) -> bool:
        """The desk took the stop and is ending the call."""
        with self.lock:
            if self.stops.get(business) != rid:
                return False
            self.stops.pop(business, None)
        self._say(business, rid, "done", "VECTOR's desk is ending the call; its notes and what it made are kept.")
        self.log(event="desk_starter", result="stopping", business=business, request_id=rid)
        return True

    def consume(self, business: str, rid: str) -> bool:
        """The desk run's ticket names its start request: true once, for a
        request this broker dispatched for this business within its time."""
        now = self.clock()
        with self.lock:
            found = self.started.get(rid)
            if found is None or found[0] != business or found[1] < now:
                return False
            del self.started[rid]
        self._say(business, rid, "done", "VECTOR's desk is starting.")
        return True

    # ---- the store

    def _say(self, business: str, rid: str, state: str, line: str) -> None:
        self._store("POST", f"/v1/desk/requests/{rid}/state", business, {"schema": 1, "state": state, "line": line})

    def _store(self, method: str, path: str, business: str, body: dict | None = None) -> tuple:
        token = self.relay.token() if self.relay is not None else None
        if not getattr(self.relay, "url", "") or token is None:
            return 0, None
        base = self.relay.url.rsplit("/v1/", 1)[0]
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Accept": "application/json", "User-Agent": "agent-broker"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":")).encode("ascii")
        try:
            status, raw = self.relay.send(base + path, headers, data, STORE_SECONDS, method=method)
        except Exception:  # noqa: BLE001
            return 0, None
        try:
            return status, json.loads(raw)
        except (ValueError, TypeError):
            return status, None


__all__ = ["DeskStarter", "Keep", "canonical", "encode_record", "terms", "DESK_WORKFLOW"]
