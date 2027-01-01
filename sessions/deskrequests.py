"""Starting and stopping VECTOR's desk from the app (docs/desk.md, "Start and
stop from the app"; docs/sessions.md, "VECTOR's desk in the app").

An owner asks the store with their own sign-in. The store keeps the request,
signs its record, and the account broker carries it out:

  * `start`: the broker dispatches the business's desk workflow with its
    events App, naming the request; the run's prepare job accepts that
    dispatch only with the owner's signed record, and its ticket only if the
    broker dispatched that very request, once.
  * `stop`: the broker tells the running desk, on its session grant, to end
    its call; the desk writes its `stop` file and ends as at the end of a
    call (its notes and what it made are kept).

A start may be `mode: sign_in` (`bromigos desk sign-in`): a desk with no
call, which opens Google's sign-in in the desk's Chrome for the owner to sign
VECTOR's seat in over the live view's wheel, and closes once it is signed in.

The broker reads the queued requests on the writers' port as the relay and
says how each went. A request nobody carried out lapses after LIVE_SECONDS.

One open request a company at a time: a request is open while it is
`queued` or `carried` and younger than LIVE_SECONDS. That is the lock another
ask meets (409 `desk_request_pending`, with `until`, when it lapses by
itself). It clears when the broker says how the request went (`done`, or
`refused`, as it does within about a minute and a half for a run that failed
before its ticket), or at `until` at the latest: no one clears it by hand.
The same owner asking the same thing again (the same action, mode and date)
gets that open request back (`status: open`) to follow, so a command run
again after a Ctrl-C picks up its own start instead of being refused by it.
Members ask nothing here: starting and stopping the desk is an owner's.

The record, signed with the store's resolution key over DESK_REQUEST_DOMAIN
and canonical JSON (its own context: never a resolution's, an order's or a
desk grant's):

    R = {v: 1, tenant, request_id, action, given_by, role, given_at,
         expires_at, date?, mode?}

`mode` is in the record only for a sign-in (`sign_in`); a start without it is
a call, as before.

Standard library only; the caller holds the transaction and the tenant.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta

ACTIONS = ("start", "stop")
MODES = ("call", "sign_in")
DESK_REQUEST_DOMAIN = b"org.bromigos.sessions.desk-request:v1\n"
LIVE_SECONDS = 600
# queued: kept, not yet taken by the broker; carried: the broker dispatched the
# run (start) or told the desk (stop); done, refused: how it went.
STATES = ("queued", "carried", "done", "refused")
REQUEST_RE = re.compile(r"dsr_[0-9a-f]{24}")
_KEY_RE = re.compile(r"[0-9a-f]{32}")
_DATE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_LINE_RE = re.compile(r"[^\x00-\x1f\x7f]{1,200}")

SAY = {
    "start": "Starting VECTOR's desk: its machine is asked for now and is up in a few minutes.",
    "stop": "Stopping VECTOR's desk: it ends the call as at its end, and keeps its notes and what it made.",
    "sign_in": "Starting VECTOR's desk with no call, for its seat's sign-in: its machine is up in a few minutes.",
}
PENDING_SAY = "A start or stop of VECTOR's desk is still being carried out."


def _iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def check_ask(data) -> str | None:
    """None when `data` is a well-formed ask, else what is wrong."""
    if not isinstance(data, dict) or set(data) - {"schema", "key", "action", "date", "mode"}:
        return "fields"
    if data.get("schema") != 1 or isinstance(data.get("schema"), bool):
        return "schema"
    if not isinstance(data.get("key"), str) or not _KEY_RE.fullmatch(data["key"]):
        return "key"
    if data.get("action") not in ACTIONS:
        return "action"
    if "date" in data and (data["action"] != "start" or not isinstance(data["date"], str) or not _DATE_RE.fullmatch(data["date"])):
        return "date"
    if "mode" in data and (data["action"] != "start" or data["mode"] not in MODES or (data["mode"] == "sign_in" and "date" in data)):
        return "mode"
    return None


def _mode(record) -> str:
    return "sign_in" if isinstance(record, dict) and record.get("mode") == "sign_in" else "call"


def _answer(row, status: str) -> dict:
    """A request as its asker and the broker see it."""
    return {"status": status, "request_id": row["id"], "action": row["action"], "state": row["state"], "line": row["line"],
            "say": SAY["sign_in" if row["action"] == "start" and _mode(row["record"]) == "sign_in" else row["action"]], "record": row["record"], "sig": row["sig"], "at": _iso(row["given_at"])}


def _row(r) -> dict:
    return {"id": r[0], "key": r[1], "action": r[2], "given_by": r[3], "given_at": r[4], "date": r[5], "record": r[6], "sig": r[7],
            "state": r[8], "line": r[9], "updated_at": r[10]}


# Each read's SQL is written out whole, the columns in `_row`'s order: nothing is
# put together at run time, so only bound parameters (%s) ever reach a query
# (control#4430: the scan reads an f-string query as an injection).
# sessions/tests/test_desk_requests_sql.py holds every `execute` here to that, and runs
# each read on a real Postgres row to show its columns land where `_row` reads them.
_BY_KEY = ("SELECT id, key, action, given_by, given_at, call_date, record, sig, state, line, updated_at FROM desk_request "
           "WHERE tenant_id = %s AND key = %s")
_OPEN = ("SELECT id, key, action, given_by, given_at, call_date, record, sig, state, line, updated_at FROM desk_request "
         "WHERE tenant_id = %s AND state IN ('queued', 'carried') AND given_at > %s ORDER BY given_at DESC LIMIT 1")
_BY_ID = ("SELECT id, key, action, given_by, given_at, call_date, record, sig, state, line, updated_at FROM desk_request "
          "WHERE tenant_id = %s AND id = %s")
_QUEUED = ("SELECT id, key, action, given_by, given_at, call_date, record, sig, state, line, updated_at FROM desk_request "
           "WHERE tenant_id = %s AND state = 'queued' AND given_at > %s ORDER BY given_at")


def ask(conn, tenant_id: str, slug: str, sub: str, role: str, data: dict, now: datetime, sign) -> tuple:
    """An owner's start or stop. `sign(record, domain)` is the store's
    signer; it raises when there is no key (the caller answers 503)."""
    if role != "owner":
        return 403, {"error": {"code": "owners_only", "message": "starting and stopping the desk is an owner's"},
                     "say": "Only an owner of this company starts or stops VECTOR's desk."}
    conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant_id,))
    same = conn.execute(_BY_KEY, (tenant_id, data["key"])).fetchone()
    if same is not None:
        row = _row(same)
        if row["action"] != data["action"] or row["given_by"] != sub or _mode(row["record"]) != data.get("mode", "call"):
            return 409, {"error": {"code": "conflict", "message": "that key names another request"}}
        return 202, _answer(row, "duplicate")
    open_ = conn.execute(_OPEN, (tenant_id, now - timedelta(seconds=LIVE_SECONDS))).fetchone()
    if open_ is not None:
        row = _row(open_)
        # The same owner asking the same again (`bromigos desk sign-in` run again after a Ctrl-C, 2026-12-10): that
        # request, still open, to follow, never "another start" refused for up to ten minutes by their own first ask.
        if row["given_by"] == sub and row["action"] == data["action"] and _mode(row["record"]) == data.get("mode", "call") \
                and (row["date"] or None) == (data.get("date") or None):
            return 202, _answer(row, "open")
        until = row["given_at"] + timedelta(seconds=LIVE_SECONDS)
        return 409, {"error": {"code": "desk_request_pending", "message": "another start or stop is being carried out"}, "say": PENDING_SAY,
                     "until": _iso(until)}
    request_id = "dsr_" + secrets.token_hex(12)
    at = now.replace(microsecond=0)
    record = {"v": 1, "tenant": slug, "request_id": request_id, "action": data["action"], "given_by": sub, "role": role,
              "given_at": _iso(at), "expires_at": _iso(at + timedelta(seconds=LIVE_SECONDS))}
    if data.get("date"):
        record["date"] = data["date"]
    if data.get("mode") == "sign_in":
        record["mode"] = "sign_in"
    sig = sign(record, DESK_REQUEST_DOMAIN)
    conn.execute("INSERT INTO desk_request (tenant_id, id, key, action, given_by, given_at, call_date, record, sig, state, updated_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s)",
                 (tenant_id, request_id, data["key"], data["action"], sub, at, data.get("date"), _json(record), sig, at))
    row = {"id": request_id, "action": data["action"], "given_at": at, "record": record, "sig": sig, "state": "queued", "line": None}
    return 202, _answer(row, "queued")


def get(conn, tenant_id: str, request_id: str, now: datetime) -> dict | None:
    """One request's state, a lapsed one as `refused` with its line."""
    r = conn.execute(_BY_ID, (tenant_id, request_id)).fetchone()
    if r is None:
        return None
    row = _row(r)
    if row["state"] == "queued" and row["given_at"] <= now - timedelta(seconds=LIVE_SECONDS):
        row["state"], row["line"] = "refused", "Nobody carried it out in time: the lab's broker didn't take it."
    return {**_answer(row, row["state"]), "updated_at": _iso(row["updated_at"])}


def pending(conn, tenant_id: str, now: datetime) -> list:
    """The queued requests the broker has yet to carry out, oldest first."""
    rows = conn.execute(_QUEUED, (tenant_id, now - timedelta(seconds=LIVE_SECONDS))).fetchall()
    return [{"request_id": row["id"], "action": row["action"], "date": row["date"], "record": row["record"], "sig": row["sig"]}
            for row in map(_row, rows)]


def set_state(conn, tenant_id: str, request_id: str, data, now: datetime) -> tuple:
    """The broker says how a request went: `carried` (dispatched, or told the
    desk), then `done` or `refused`, each with a plain line."""
    if not isinstance(data, dict) or set(data) - {"schema", "state", "line"} or data.get("state") not in STATES[1:]:
        return 400, {"error": {"code": "bad_request", "message": "{state: carried|done|refused, line}"}}
    line = data.get("line")
    if not isinstance(line, str) or not _LINE_RE.fullmatch(line):
        return 400, {"error": {"code": "bad_request", "message": "a line of 1 to 200 printable characters"}}
    r = conn.execute("SELECT state FROM desk_request WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant_id, request_id)).fetchone()
    if r is None:
        return 404, {"error": {"code": "not_found", "message": "no such request"}}
    allowed = {"queued": ("carried", "done", "refused"), "carried": ("done", "refused")}.get(r[0], ())
    if data["state"] not in allowed:
        return 409, {"error": {"code": "conflict", "message": f"a request that is {r[0]} cannot become {data['state']}"}}
    conn.execute("UPDATE desk_request SET state = %s, line = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                 (data["state"], line, now, tenant_id, request_id))
    return 200, {"request_id": request_id, "state": data["state"]}


def _json(value):
    from psycopg.types.json import Jsonb

    return Jsonb(value)
