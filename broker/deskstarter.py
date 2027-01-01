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
    "request_sig"}`, and `"mode": "sign-in"` for a sign-in's start (the
    record's `mode: sign_in`, `bromigos desk sign-in`): a desk with no call,
    for the owner to sign VECTOR's seat in over the live view's wheel. The run's prepare job accepts a dispatch by an App only
    with such a record of an owner's; its ticket job's ticket comes only if
    this broker dispatched that very request, once (`consume`), within its
    ten minutes. Nothing else can start a desk this way: a person in
    allowed_actors starts it as before.
  * `stop`: when a desk of the business is running (its supervisor asked
    within LIVE_DESK_SECONDS), the desk is told on its session grant
    (`GET /v1/session/desk/stop`) and ends its call as at its end; it says so
    (`POST /v1/session/desk/stopping`), and the request is done. No desk
    running: the request is refused, in those words.

It also carries out VECTOR's joins by the calendar (meetjoins.py, docs/desk.md
"Joining by the calendar"): `start_join` dispatches the desk with
`{"date", "meet", "join"}`, where `join` is the broker's own id of that
calendar event (`dsj_`), spent at the ticket like a request; `cancel_join`
takes a cancelled event's join back, and tells a desk already running for
it to end the call. A join is never sent to the store: it is the broker's.

For a business whose desk is an always-on service (`services`;
deskservice.py, docs/desk-always-on.md) no desk is dispatched: a start or a
join is *offered* (`offer`, the desk's `GET /v1/desk/offer`) and taken once
by the desk (`POST /v1/desk/call`, `consume`), on the same terms and in the
same time as a ticket takes it. A cancelled join is taken back the same way.
While that desk is tried out (`named`: a business's Meet codes), it is offered
those calls alone, by the calendar, and the seat's sign-in, whose browser
profile is its own; every other call, and an owner's start, which names no
Meet, stays the workflow's. A call offered to it is never a workflow's to take
(`offered`).
For the businesses in `prepares` (all of `services` in the lab) a call's
offer is shown only once its page and memory are ready (deskcalls.py): the
start or join dispatches `desk-prepare.yml` with the inputs desk.yml would
have had, whose job hands them to the broker, which calls `prepared`. A
seat's sign-in has no page and is shown at once. After the call, `finish`
dispatches `desk-finish.yml` for the outputs the desk handed back. Where the
business's `forge_starts` lists its control repository for `desk-prepare` and
`desk-finish`, both runs are the lab's forge's (forgestart.py), told the
offer's id alone (`told`); a call's finish runs where its page was made, and
one that failed on the forge is started again (`finish_again`).
What was offered is in memory, so a broker that starts again knows nothing of
it. The owners' starts among the offers are written down beside the calls
(deskcalls.py `keep_open`): the next broker refuses each at its first pass, in
words that say to start it again. A calendar's join is started again by itself
(meetjoins.py). An owner's start no desk took in its ten minutes is refused too.

Each request's outcome goes back to the store (`POST /v1/desk/requests/{id}/
state`): `carried` with what was done, then `done` or `refused`. A dispatched
start whose run ends before its ticket (2026-12-09: the prepare job refused
it 20 s in, and `bromigos desk sign-in` waited on, with "another start or
stop is being carried out" for ten minutes) is watched: every WATCH_SECONDS
the broker reads the desk workflow's dispatched runs since; the run named for
that start (run-name `desk sign-in`, or `desk <date|today>`) that finished
failed refuses the request with its failed job and its `::error::` line
(the tick keeper's read: `checks: read`), so the asker hears why at once and
the store's lock on another start is gone. A record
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

from tickkeeper import FAILED, Keep, TickKeeper, _clean, _iso, _parse_time, error_line

DESK_WORKFLOW = "desk.yml"
PREPARE_WORKFLOW = "desk-prepare.yml"     # deskcalls.py: the always-on desk's call page and memory
FINISH_WORKFLOW = "desk-finish.yml"       # deskcalls.py: what the always-on desk's call leaves behind
POLL_SECONDS = 15
LIVE_DESK_SECONDS = 60          # a desk asks for its stop every 15 s: quieter than this is not running
START_SECONDS = 600             # the store's LIVE_SECONDS: a dispatched start's ticket is good this long
STORE_SECONDS = 10.0
WATCH_SECONDS = 15              # a dispatched start's run is read this often until its ticket or its end
FINISH_TRIES = 3                # a finish run on the lab's forge that failed is started again, this many starts in all
FINISH_SECONDS = 300            # and no sooner after the last start than this, times the starts so far
RESTARTED_LINE = "The lab restarted before VECTOR's desk took this. Start it again."
LATE_LINE = "VECTOR's desk didn't take this in time. Start it again in a few minutes."
_REQUEST_RE = re.compile(r"dsr_[0-9a-f]{24}")
_JOIN_RE = re.compile(r"dsj_[0-9a-f]{24}")
_MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")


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
    if why.startswith("forge_"):
        return "The lab's forge didn't take the desk's start. Try again in a few minutes."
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
    if "mode" in record and (action != "start" or record["mode"] not in ("call", "sign_in")):
        return "mode"
    return None


# Which desk an owner is about to sign the seat in on: the two keep their sign-ins apart.
SIGNS_IN_THE_SERVICE = "This signs the seat in on VECTOR's always-on desk, which keeps a sign-in of its own. It has taken the start and opens Google's page."
# Its desk asks for an offer every few seconds: a sign-in it hasn't taken by then is refused with why, never left for the person to wait on.
SIGN_IN_TAKEN_SECONDS = 120
SIGN_IN_NOT_TAKEN = ("VECTOR's always-on desk didn't take the sign-in within two minutes: it is in a call, or down. Nothing was opened. "
                     "`bromigos desk doctor` says which; then run this again.")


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
        self.joined: dict = {}         # business -> the join whose desk took its ticket
        # The businesses whose desk is an always-on service (deskservice.py): offered, never dispatched.
        self.services: set = set()
        self.named: dict = {}       # business -> the Meet codes its always-on desk takes; not here: every call
        self.offers: dict = {}         # request or join id -> {kind, id, date, meet?, mode?, end?, opens?}
        # The service businesses whose calls are prepared by desk-prepare.yml first (deskcalls.py),
        # and the offers waiting for it: not shown to the desk until `prepared`.
        self.prepares: set = set()
        self.waiting: dict = {}        # request or join id -> business
        self.watched: dict = {}        # request id -> {business, at (dispatched), title (its run-name), read (last read)}
        # The always-on desk's two runs on the lab's forge (docs/desk-always-on.md, "On the lab's forge"): forgestart.ForgeStarter, or None;
        # how a run stands there, `(business, repository, run) -> the forge's word or ""`; and what an offer's run is told when it asks.
        self.forge = None
        self.forge_state = None
        self.inputs: dict = {}         # request or join id -> the inputs desk-prepare.yml has on GitHub
        self.calls = None              # deskcalls.DeskCalls, where the desk is a service (`keeps`)
        self.lost: dict = {}           # request id -> business: offered by a broker before this one, to be refused
        # Told when a desk takes a join's ticket (meetjoins.py `MeetJoins.taken`): which calls a desk joined, for the shift doctor.
        self.on_taken = None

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
        self.refuse_the_lost(business)
        self.finish_again(business)
        status, answer = self._store("GET", "/v1/desk/requests", business)
        if status != 200 or not isinstance(answer, dict):
            return []
        out = []
        for request in (answer.get("requests") or [])[:5]:
            out.append(self._carry(business, request))
        self.untaken(business)
        self.watch(business)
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

    def _on_the_service(self, business: str, meet: str = "", sign_in: bool = False) -> bool:
        """Whether the business's always-on desk takes this call (or the seat's sign-in), not the workflow's."""
        if business not in self.services:
            return False
        return business not in self.named or sign_in or meet.rsplit("/", 1)[-1] in self.named[business]

    def offered(self, rid: str) -> bool:
        """This start or join is the always-on desk's: no workflow run's ticket may spend it."""
        with self.lock:
            return rid in self.offers

    def _start(self, business: str, rid: str, record: dict, sig: str) -> str:
        now = self.clock()
        with self.lock:
            if (self.offers.get(rid) or {}).get("mode") == "sign_in":
                return "offered"            # its desk has yet to take it
        if self._on_the_service(business, sign_in=record.get("mode") == "sign_in"):
            offer = {"kind": "request", "id": rid, "date": record.get("date") or ""}
            sign_in = record.get("mode") == "sign_in"
            if sign_in:
                offer["mode"] = "sign_in"
            prepare = business in self.prepares and not sign_in
            with self.lock:
                self.started[rid] = (business, now + START_SECONDS)
                self.offers[rid] = offer
                if prepare:
                    self.waiting[rid] = business
            self._keep()
            if prepare:
                inputs = {"date": record.get("date") or "", "request": encode_record(record), "request_sig": sig}
                word, more = self._prepare(business, rid, inputs, now)
                if word:
                    with self.lock:
                        self.started.pop(rid, None)
                        self.offers.pop(rid, None)
                        self.waiting.pop(rid, None)
                        self.inputs.pop(rid, None)
                    self._keep()
                    self._say(business, rid, "refused", app_line(business, word))
                    self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason=word, workflow=PREPARE_WORKFLOW)
                    return "refused"
                with self.lock:
                    self.watched[rid] = {"business": business, "at": now, "read": now, "workflow": PREPARE_WORKFLOW,
                                         "title": f"desk prepare {record.get('date') or 'today'}", **more}
                self._say(business, rid, "carried", "VECTOR's desk is getting the call's page and the earlier calls ready; it joins in a minute or two.")
                self.log(event="desk_starter", result="preparing", business=business, request_id=rid, **more)
                return "preparing"
            if not sign_in:
                # A sign-in is carried once its desk has it (`consume`): the command that asked then finds that desk, not one at rest.
                self._say(business, rid, "carried", "Offered to VECTOR's desk: it takes it in a few seconds.")
            self.log(event="desk_starter", result="offered", business=business, request_id=rid)
            return "offered"
        keep = self.keep[business]
        token, why = self._token(business, keep, now)
        if not token:
            self._say(business, rid, "refused", app_line(business, why))
            self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason=why)
            return "refused"
        repo, branch = self.repos[business]
        inputs = {"date": record.get("date") or "", "request": encode_record(record), "request_sig": sig}
        sign_in = record.get("mode") == "sign_in"
        if sign_in:
            # Only for a sign-in: a call's start names no mode, so it works with a workflow from before modes.
            inputs["mode"] = "sign-in"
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
        with self.lock:
            self.watched[rid] = {"business": business, "at": now, "read": now,
                                 "title": "desk sign-in" if sign_in else f"desk {record.get('date') or 'today'}"}
        self._say(business, rid, "carried", "Asked GitHub to start VECTOR's desk for its seat's sign-in: this is the desk that starts for each call; its machine is up in a few minutes." if sign_in
                  else "Asked GitHub to start VECTOR's desk: its machine is up in a few minutes.")
        self.log(event="desk_starter", result="dispatched", business=business, request_id=rid)
        return "dispatched"

    def untaken(self, business: str) -> list:
        """Sign-ins its always-on desk hasn't taken in time: refused, so the command that asked ends with the reason. The request ids."""
        by = self.clock() + START_SECONDS - SIGN_IN_TAKEN_SECONDS
        with self.lock:
            late = [rid for rid, offer in self.offers.items() if offer.get("mode") == "sign_in" and self.started.get(rid, ("", 0))[0] == business
                    and self.started[rid][1] <= by]
            for rid in late:
                del self.offers[rid], self.started[rid]
        for rid in late:
            self._say(business, rid, "refused", SIGN_IN_NOT_TAKEN)
            self.log(event="desk_starter", result="not_taken", business=business, request_id=rid)
        return late

    def watch(self, business: str) -> list:
        """A dispatched start of the business whose run ended failed before
        its ticket: the request refused with the run's failed job and error
        line. The request ids refused."""
        now = self.clock()
        with self.lock:
            late = [rid for rid in self.offers if _REQUEST_RE.fullmatch(rid) and self.started.get(rid, ("", now))[0] == business and self.started[rid][1] < now]
            for rid in late:
                for held in (self.started, self.offers, self.waiting, self.inputs):
                    held.pop(rid, None)
            for rid in [r for r, w in self.watched.items() if r not in self.started or self.started[r][1] < now]:
                del self.watched[rid]       # its ticket spent it, or its time ran out
            due = [(rid, dict(w)) for rid, w in self.watched.items() if w["business"] == business and now - w["read"] >= WATCH_SECONDS]
            for rid, _w in due:
                self.watched[rid]["read"] = now
        for rid in late:
            self._say(business, rid, "refused", LATE_LINE)
            self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason="not_taken")
        refused = late
        for rid, w in due:
            line = self._failed_run(business, w, now)
            if line is None:
                continue
            with self.lock:
                if self.watched.pop(rid, None) is None or self.started.get(rid, ("",))[0] != business:
                    continue
                del self.started[rid]
                for held in (self.offers, self.waiting, self.inputs):
                    held.pop(rid, None)
            self._say(business, rid, "refused", line)
            self.log(event="desk_starter", result="run_failed", business=business, request_id=rid, reason=line[:160])
            refused.append(rid)
        self._keep()
        return refused

    # ---- what outlives this process (deskcalls.py)

    def keeps(self, calls) -> None:
        self.calls, self.lost = calls, dict(calls.open)

    def _keep(self) -> None:
        if self.calls is not None:
            with self.lock:
                kept = {**self.lost, **{rid: self.started[rid][0] for rid in self.offers if _REQUEST_RE.fullmatch(rid) and rid in self.started}}
            self.calls.keep_open(kept)

    def refuse_the_lost(self, business: str) -> None:
        """An owner's start a broker before this one had offered: nobody can
        take it any more, so its asker is told, until the store has heard it."""
        for rid in [r for r, b in self.lost.items() if b == business]:
            status = self._say(business, rid, "refused", RESTARTED_LINE)
            if status not in (200, 404, 409):       # (409: it was taken, or refused, before)
                continue
            with self.lock:
                self.lost.pop(rid, None)
            self._keep()
            self.log(event="desk_starter", result="refused", business=business, request_id=rid, reason="restarted")

    def finish_again(self, business: str) -> None:
        """A call's finish run on the lab's forge that ended failed is started again: what the desk left is still held."""
        now = self.clock()
        for fid, held in self.calls.unfinished(business) if self.calls is not None and self.forge_state is not None else ():
            if now - held["started"] < FINISH_SECONDS * held["tries"] or held["tries"] > FINISH_TRIES:
                continue
            # Without a number nobody asked in all that time: as good as a run that failed.
            said = self.forge_state(business, self.repos[business][0], held["run"]) if held["run"] else "failure"
            if said == "success":
                self.calls.done(business, fid, held["run"])       # its own word didn't arrive
            elif said in ("failure", "cancelled", "skipped"):
                if held["tries"] == FINISH_TRIES:
                    self.calls.running(fid, held["run"], again=True)
                    self.log(event="desk_starter", result="finish_failed", business=business, finished=fid, forge_run=held["run"], tries=FINISH_TRIES)
                    continue
                word = self.finish(business, fid, held["date"], held["issue"], "forge")
                self.log(event="desk_starter", result="finish_again", business=business, finished=fid, forge_run=held["run"], reason=word or "started")
                if word:
                    self.calls.running(fid, held["run"])           # asked again later

    def _failed_run(self, business: str, w: dict, now: float) -> str | None:
        """The plain line of the start's run that finished failed, or None
        (still queued or running, not found yet, or GitHub not read)."""
        if "forge_run" in w:
            said = self.forge_state(business, self.repos[business][0], w["forge_run"]) if self.forge_state is not None and w["forge_run"] else ""
            return f"VECTOR's desk didn't start: its run on the lab's forge ended as {said} (run {w['forge_run']})." if said in ("failure", "cancelled", "skipped") else None
        keep = self.keep[business]
        token, _why = self._token(business, keep, now)
        if not token:
            return None
        repo = self.repos[business][0]
        since = _iso(w["at"] - 60)
        workflow = w.get("workflow") or DESK_WORKFLOW
        status, _headers, raw = self._call(keep, "GET", f"/repos/{repo}/actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page=10"
                                           f"&created=%3E%3D{since}", token, now)
        if status != 200:
            return None
        found = [r for r in self._runs(raw) if r.get("display_title") == w["title"] and isinstance(r.get("id"), int)
                 and (_parse_time(r.get("created_at")) or 0) >= w["at"] - 30]
        run = min(found, key=lambda r: _parse_time(r.get("created_at")) or 0, default=None)
        if run is None or run.get("status") != "completed" or run.get("conclusion") not in FAILED + ("cancelled",):
            return None
        job, error = "", ""
        status, _headers, raw = self._call(keep, "GET", f"/repos/{repo}/actions/runs/{run['id']}/jobs?per_page=30", token, now)
        if status == 200:
            try:
                jobs = json.loads(raw).get("jobs") or []
            except (ValueError, AttributeError):
                jobs = []
            failed = next((j for j in jobs if isinstance(j, dict) and j.get("conclusion") in FAILED), None)
            if failed is not None:
                job = _clean(failed.get("name"), 40)
                if isinstance(failed.get("id"), int):
                    status, _headers, raw = self._call(keep, "GET", f"/repos/{repo}/check-runs/{failed['id']}/annotations?per_page=20", token, now)
                    if status == 200:
                        error = _clean(error_line(raw), 140)
        line = "VECTOR's desk didn't start: its run " + (f"failed in {job}" if job else str(run.get("conclusion")).replace("_", " "))
        return (line + (f": {error}" if error else "."))[:200]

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

    # ---- a join by the calendar (meetjoins.py)

    def start_join(self, business: str, join: str, date: str, meet: str, until: float, opens: float = 0.0) -> str:
        """Dispatch the desk for one calendar event VECTOR's seat is invited
        to: `dispatched`, or the word for why not (the log's). `until`, the
        event's end, goes with the offer, so the desk knows when the call is
        over. An always-on desk is not shown the call before `opens`: its
        page is made ahead of time, and VECTOR still joins only minutes
        before the start."""
        if business not in self.repos or not _JOIN_RE.fullmatch(join) or not _MEET_RE.fullmatch(meet) or not _DATE_RE.fullmatch(date):
            return "refused"
        now = self.clock()
        if self._on_the_service(business, meet):
            prepare = business in self.prepares
            with self.lock:
                self.started[join] = (business, until)
                self.offers[join] = {"kind": "join", "id": join, "date": date, "meet": meet, "end": int(until), "opens": opens}
                if prepare:
                    self.waiting[join] = business
            if not prepare:
                return "offered"
            word, _more = self._prepare(business, join, {"date": date, "meet": meet, "join": join}, now)
            if word:
                with self.lock:
                    self.started.pop(join, None)
                    self.offers.pop(join, None)
                    self.waiting.pop(join, None)
                    self.inputs.pop(join, None)
                return word
            return "preparing"
        keep = self.keep[business]
        token, why = self._token(business, keep, now)
        if not token:
            return why or "no_token"
        repo, branch = self.repos[business]
        body = json.dumps({"ref": branch, "inputs": {"date": date, "meet": meet, "join": join}}, separators=(",", ":")).encode()
        with self.lock:
            self.started[join] = (business, until)
        status, headers, _raw = self._call(keep, "POST", f"/repos/{repo}/actions/workflows/{DESK_WORKFLOW}/dispatches", token, now, body)
        if status not in (200, 204):
            with self.lock:
                self.started.pop(join, None)
            word, _more = self._refused(keep, "dispatch", status, headers, now)
            return word or "refused"
        return "dispatched"

    def awaiting(self, business: str, join: str) -> bool:
        """A dispatched join whose desk has not taken its ticket yet."""
        with self.lock:
            found = self.started.get(join)
            return found is not None and found[0] == business and found[1] >= self.clock()

    def desk_running(self, business: str) -> bool:
        """A desk of the business asked for its stop within LIVE_DESK_SECONDS."""
        with self.lock:
            return self.clock() - self.seen.get(business, -1e12) <= LIVE_DESK_SECONDS

    def live(self) -> list:
        """The businesses with a desk in a call now, or about to be: one that
        asked for its stop within LIVE_DESK_SECONDS, or a start or a join
        dispatched whose ticket is still good. For what must not roll the
        lab under a call (labpins.py, the pin pull request's merge)."""
        with self.lock:
            now = self.clock()
            found = {b for b, at in self.seen.items() if now - at <= LIVE_DESK_SECONDS}
            found |= {business for business, until in self.started.values() if until >= now}
        return sorted(found)

    def cancel_join(self, business: str, join: str) -> bool:
        """A cancelled event's join: its ticket is refused from now on, and a
        desk running for it is told to end the call. Whether a desk was told."""
        with self.lock:
            found = self.started.get(join)
            if found is not None and found[0] == business:
                del self.started[join]
                self.offers.pop(join, None)
                self.waiting.pop(join, None)
                self.inputs.pop(join, None)
            running = self.joined.get(business) == join and self.clock() - self.seen.get(business, -1e12) <= LIVE_DESK_SECONDS
            if running:
                self.stops[business] = join
        return running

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
        if _JOIN_RE.fullmatch(rid):
            self.log(event="desk_starter", result="stopping", business=business, join=rid, reason="event_cancelled")
            return True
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
            offer = self.offers.pop(rid, None) or {}
            self.waiting.pop(rid, None)
            self.inputs.pop(rid, None)
            if _JOIN_RE.fullmatch(rid):
                self.joined[business] = rid
        self._keep()
        if _JOIN_RE.fullmatch(rid):
            self.log(event="desk_starter", result="ticket", business=business, join=rid)
            if self.on_taken is not None:
                self.on_taken(business, rid)
            return True
        self._say(business, rid, "done", SIGNS_IN_THE_SERVICE if offer.get("mode") == "sign_in" else "VECTOR's desk is starting.")
        return True

    def offer(self, business: str, rid: str | None = None) -> dict | None:
        """The call offered to the business's always-on desk: the given id's,
        or the first that is still good (a join's before a request's, then
        the earliest). None when there is none, or before its time (`opens`).
        Taking it is `consume`."""
        if business not in self.services:
            return None
        now = self.clock()
        with self.lock:
            live = [(found[1], key) for key, found in self.started.items()
                    if found[0] == business and found[1] >= now and key in self.offers and key not in self.waiting and (rid is None or key == rid)
                    and self.offers[key].get("opens", 0) <= now]
            if not live:
                return None
            _until, key = min(live, key=lambda item: (not _JOIN_RE.fullmatch(item[1]), item[0], item[1]))
            return {k: v for k, v in self.offers[key].items() if k != "opens"}

    def makes_the_page(self, business: str, meet: str) -> bool:
        """Whether a join to this call has its page made first (desk-prepare.yml), for the always-on desk."""
        return business in self.prepares and self._on_the_service(business, meet)

    def prepared(self, business: str, rid: str) -> bool:
        """desk-prepare.yml handed the call's page and memory for this offer
        (deskcalls.py): it is shown to the desk from now on. False for an
        offer that is not waiting for it (taken back, timed out, another
        business's)."""
        with self.lock:
            found = self.started.get(rid)
            if self.waiting.get(rid) != business or found is None or found[0] != business or found[1] < self.clock():
                return False
            del self.waiting[rid]
            self.inputs.pop(rid, None)
            self.watched.pop(rid, None)
        if _REQUEST_RE.fullmatch(rid):
            self._say(business, rid, "carried", "Offered to VECTOR's desk with the call's page: it takes it in a few seconds.")
        self.log(event="desk_starter", result="offered", business=business, **({"join": rid} if _JOIN_RE.fullmatch(rid) else {"request_id": rid}))
        return True

    def finish(self, business: str, finished: str, date: str, issue: int, place: str = "") -> str:
        """Dispatch desk-finish.yml for an always-on desk's call: "" when
        GitHub took it, else the word why not (the log's). `place`: `forge`
        for a call whose page is on the lab's forge, which only a run there
        can write."""
        if business not in self.repos:
            return "no_starter"
        if place == "forge":
            if self.calls is not None:
                self.calls.running(finished, 0)         # the run may ask before its number is back
            word, run = self._on_the_forge(business, "desk-finish", {"finished": finished})
            if self.calls is not None and not word:
                self.calls.running(finished, run, again=True)
                if not run:
                    self.log(event="desk_starter", result="finish_unnumbered", business=business, finished=finished)
            return word
        return self._dispatch(business, FINISH_WORKFLOW, {"finished": finished, "date": date, "issue": str(issue)}, self.clock())

    def told(self, business: str, rid: str) -> dict | None:
        """What desk-prepare.yml has as its inputs on GitHub, for its run on
        the lab's forge that names this offer: while the offer waits for it."""
        with self.lock:
            found = self.started.get(rid)
            if self.waiting.get(rid) != business or found is None or found[0] != business or found[1] < self.clock():
                return None
            return dict(self.inputs[rid]) if rid in self.inputs else None

    def _prepare(self, business: str, rid: str, inputs: dict, now: float) -> tuple:
        """desk-prepare.yml started for this offer, on the lab's forge where the
        business's setting lists its control repository for both of the desk's
        kinds, else on GitHub: ("", what to watch it by) or (why not, {})."""
        repo = self.repos[business][0]
        if self.forge is None or not all(self.forge.may(business, kind, repo) for kind in ("desk-prepare", "desk-finish")):
            return self._dispatch(business, PREPARE_WORKFLOW, inputs, now), {}
        with self.lock:
            self.inputs[rid] = inputs
        word, run = self._on_the_forge(business, "desk-prepare", {"offer": rid})
        return word, {} if word else {"forge_run": run}

    def _on_the_forge(self, business: str, kind: str, inputs: dict) -> tuple:
        said, run = self.forge.start(business, kind, self.repos[business][0], inputs) if self.forge is not None else ("not_allowed", 0)
        return ("" if said == "started" else f"forge_{said}"), run

    def _dispatch(self, business: str, workflow: str, inputs: dict, now: float) -> str:
        """One workflow_dispatch on the control repository's default branch with
        the events App: "" when GitHub took it, else the word why not."""
        keep = self.keep[business]
        token, why = self._token(business, keep, now)
        if not token:
            return why or "no_token"
        repo, branch = self.repos[business]
        body = json.dumps({"ref": branch, "inputs": inputs}, separators=(",", ":")).encode()
        status, headers, _raw = self._call(keep, "POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches", token, now, body)
        if status in (200, 204):
            return ""
        word, _more = self._refused(keep, "dispatch", status, headers, now)
        return word or "refused"

    # ---- the store

    def _say(self, business: str, rid: str, state: str, line: str) -> int:
        return self._store("POST", f"/v1/desk/requests/{rid}/state", business, {"schema": 1, "state": state, "line": line})[0]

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
