"""A founder's new meeting from the app (docs/google.md, "A new meeting from
the app").

An owner, signed in themselves, asks the store for a meeting on their own
Google calendar, or for the free times there. The store keeps the ask, signs
its record, and the company's account broker carries it out as that founder's
own connection (broker/google_desk.py MeetingDesk), the way VECTOR's desk is started from
the app (deskrequests.py).

Whose calendar. Only an account the asker connected for the company
themselves: the newest `connection.changed` of that connection (connect.py
writes it, with the address Google verified) is theirs, and the broker says
the connection still holds that address. VECTOR's seat is nobody's own
account. Nobody asks for another person, a founder included; the broker
checks the address once more before it acts.

What the app may offer (`view`). The broker says every few seconds what it can
do (`take`): that is also how it takes the asks. A company whose broker never
said so, or has gone quiet, gets `can: false` with the reason, so no sheet asks
for what the lab can't carry out.

One ask, one meeting. The app's key names the ask: the key again is the same
ask. The same meeting asked again under a new key within LIVE_SECONDS, by the
same person, is that meeting too, unless it was refused. The broker makes the
event under an id it derives from the request, so a second try of its own finds
the event it made.

People outside the company are never told by this: they are held with the
event and wait for the `meeting_invite` act, behind the founders' `outside`
switch (docs/google.md, "Meetings").

A meeting made is one `meeting.made` event on the company's calendar session.
Free times are a read: nothing is recorded but the log's line.

The record, signed with the store's resolution key over its own domain and
canonical JSON:

    R = {v: 1, tenant, request_id, kind, given_by, role, given_at, expires_at,
         connection, account, ask}

`ask` is what the person asked: {title, start, end, guests} or {day, days,
minutes}. Standard library only; the caller holds the transaction and the
tenant.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

import calendar_feed

TYPES = ("meeting.made",)
KINDS = ("meeting", "times")
STATES = ("queued", "carried", "done", "refused")
MEETING_REQUEST_DOMAIN = b"org.bromigos.sessions.meeting-request:v1\n"
LIVE_SECONDS = {"meeting": 600, "times": 60}
LAB_QUIET_SECONDS = 120         # the broker says what it can do every few seconds
MAX_OPEN = 5                    # one person's asks still under way
MAX_GUESTS = 20                 # google_desk.py MAX_GUESTS
MAX_AHEAD_DAYS = 400
MEETING_MINUTES = (15, 480)
SLOT_MINUTES = (15, 240)        # google_desk.py MEETING_MINUTES
MAX_SLOT_DAYS = 14
KEEP_DAYS = {"meeting": 90, "times": 1}
# The most each route's body takes: over the largest its check below allows, characters JSON writes as twelve bytes
# included (tests/test_body_limits.py holds each one).
MAX_ASK_BYTES = 16 * 1024
MAX_LAB_BYTES = 64 * 1024
MAX_STATE_BYTES = 8 * 1024
REQUEST_RE = re.compile(r"mtr_[0-9a-f]{24}")
_KEY_RE = re.compile(r"[0-9a-f]{32}")
_DAY_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_TIME_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2})?(Z|[+-][0-9]{2}:[0-9]{2})")
_EMAIL_RE = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){1,5}")
_DOMAIN_RE = re.compile(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){1,5}")
_CONNECTION_RE = re.compile(r"google(\.[a-z][a-z0-9-]{0,30})?")
_ZONE_RE = re.compile(r"[A-Za-z0-9_+/-]{1,64}")
_LINE_RE = re.compile(r"[^\x00-\x1f\x7f]{1,200}")
_EVENT_URL_RE = re.compile(r"https://(www|calendar)\.google\.com/[!-~]{1,1000}")
_MEET_URL_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")

NO_LAB = "The lab can't make meetings from here yet: its account broker hasn't said it can."
QUIET = "The lab isn't answering just now: try again in a few minutes."
ACT_OFF = "This company's Google settings don't let the lab put meetings on a calendar."
NOT_CONNECTED = "Connect your own Google account in Connections first: a meeting goes on your own calendar."
NOT_MARKED = "Say in Connections what holds customers' material in this account first: until then the lab doesn't use it."
OWNERS_ONLY = "Only an owner of this company makes a meeting here, on their own calendar."
SAY = {"meeting": "Making the meeting on your calendar.", "times": "Reading when you're free."}
LAPSED = "The lab didn't take it in time. Nothing was made: try again."
UNSAID = "The lab took it but didn't say how it went. Look in your Google calendar before you ask again."


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _whole(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _json(value):
    from psycopg.types.json import Jsonb

    return Jsonb(value)


# ------------------------------------------------------------------ shapes

def check_ask(data, now: datetime) -> str | None:
    """None when `data` is a well-formed ask, else which field is wrong."""
    if not isinstance(data, dict) or data.get("schema") != 1 or isinstance(data.get("schema"), bool):
        return "schema"
    kind = data.get("kind")
    if kind not in KINDS:
        return "kind"
    if set(data) - {"schema", "key", "kind", "account"} - ({"title", "start", "minutes", "guests"} if kind == "meeting" else {"day", "days", "minutes"}):
        return "fields"
    if not isinstance(data.get("key"), str) or not _KEY_RE.fullmatch(data["key"]):
        return "key"
    if not isinstance(data.get("account"), str) or not _EMAIL_RE.fullmatch(data["account"]):
        return "account"
    if kind == "times":
        if not isinstance(data.get("day"), str) or not _DAY_RE.fullmatch(data["day"]):
            return "day"
        try:
            datetime.strptime(data["day"], "%Y-%m-%d")
        except ValueError:
            return "day"
        if not _whole(data.get("days"), 1, MAX_SLOT_DAYS):
            return "days"
        return None if _whole(data.get("minutes"), *SLOT_MINUTES) else "minutes"
    if not isinstance(data.get("title"), str) or not _LINE_RE.fullmatch(data["title"]) or data["title"] != data["title"].strip():
        return "title"
    start = _time(data.get("start"))
    if start is None or not now - timedelta(minutes=5) <= start <= now + timedelta(days=MAX_AHEAD_DAYS):
        return "start"
    if not _whole(data.get("minutes"), *MEETING_MINUTES):
        return "minutes"
    guests = data.get("guests", [])
    if not isinstance(guests, list) or len(guests) > MAX_GUESTS or not all(isinstance(g, str) and _EMAIL_RE.fullmatch(g) for g in guests):
        return "guests"
    return None


def check_lab(lab) -> bool:
    """What a broker says it can do, exactly this shape: {accounts:
    [{connection, address, marked}], act, outside, seat, time_zone,
    own_domains, own_addresses, people: [{name, address}]}."""
    def strings(value, pattern, most):
        return isinstance(value, list) and len(value) <= most and all(isinstance(v, str) and pattern.fullmatch(v) for v in value)

    if not isinstance(lab, dict) or set(lab) != {"accounts", "act", "outside", "seat", "time_zone", "own_domains", "own_addresses", "people"}:
        return False
    if not isinstance(lab["act"], bool) or not isinstance(lab["outside"], bool):
        return False
    if not isinstance(lab["seat"], str) or (lab["seat"] and not _EMAIL_RE.fullmatch(lab["seat"])):
        return False
    if not isinstance(lab["time_zone"], str) or not _ZONE_RE.fullmatch(lab["time_zone"]):
        return False
    if not strings(lab["own_domains"], _DOMAIN_RE, 10) or not strings(lab["own_addresses"], _EMAIL_RE, 10):
        return False
    accounts, people = lab["accounts"], lab["people"]
    if not isinstance(accounts, list) or len(accounts) > 10 or not isinstance(people, list) or len(people) > 20:
        return False
    for a in accounts:
        if (not isinstance(a, dict) or set(a) != {"connection", "address", "marked"} or not isinstance(a["marked"], bool)
                or not isinstance(a["connection"], str) or not _CONNECTION_RE.fullmatch(a["connection"])
                or not isinstance(a["address"], str) or not _EMAIL_RE.fullmatch(a["address"])):
            return False
    return all(isinstance(p, dict) and set(p) == {"name", "address"} and isinstance(p["name"], str) and re.fullmatch(r"[^\x00-\x1f\x7f]{1,80}", p["name"])
               and isinstance(p["address"], str) and _EMAIL_RE.fullmatch(p["address"]) for p in people)


def _slots_ok(result) -> bool:
    return (isinstance(result, dict) and set(result) == {"slots", "time_zone"} and isinstance(result["time_zone"], str)
            and _ZONE_RE.fullmatch(result["time_zone"]) is not None and isinstance(result["slots"], list) and len(result["slots"]) <= 20
            and all(isinstance(s, dict) and set(s) == {"start", "end"} and _time(s["start"]) and _time(s["end"]) for s in result["slots"]))


def _made_ok(result) -> bool:
    """What the broker says of a meeting it made: links and counts, never a
    guest's address or a word of the event."""
    return (isinstance(result, dict) and set(result) == {"url", "meet", "people", "seat", "guests_waiting"}
            and (result["url"] is None or (isinstance(result["url"], str) and _EVENT_URL_RE.fullmatch(result["url"]) is not None))
            and (result["meet"] is None or (isinstance(result["meet"], str) and _MEET_URL_RE.fullmatch(result["meet"]) is not None))
            and isinstance(result["seat"], bool) and _whole(result["people"], 0, 100) and _whole(result["guests_waiting"], 0, MAX_GUESTS))


# ------------------------------------------------------- whose account it is

# The newest connect or disconnect of each Google connection. `connection.changed` is the connections receiver's alone to
# write (sessions.py PROFILES `connect`), with the address Google verified at the sign-in.
_CONNECTED = ("SELECT DISTINCT ON (e.payload->>'connection') e.payload->>'connection', e.payload->>'action', lower(e.payload->>'as_whom'), "
              "e.actor->>'kind', e.actor->>'id' FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
              "WHERE e.tenant_id = %s AND s.anchor = 'connections:lab' AND e.type = 'connection.changed' "
              "AND e.payload->>'action' IN ('connected', 'disconnected') "
              "ORDER BY e.payload->>'connection', e.occurred_at DESC, e.recorded_at DESC, e.seq DESC")


def connected_by(conn, tenant_id: str) -> dict:
    """{connection: (address, who)} of the company's Google connections now
    connected, by the person who signed in."""
    out = {}
    for connection, action, address, kind, who in conn.execute(_CONNECTED, (tenant_id,)).fetchall():
        if isinstance(connection, str) and _CONNECTION_RE.fullmatch(connection) and action == "connected" and kind == "person" and address:
            out[connection] = (address, who)
    return out


def own_accounts(lab: dict, connected: dict, sub: str) -> list:
    """The accounts this person may put a meeting on: theirs by the record,
    still the same address at the broker, never VECTOR's seat."""
    return [a for a in lab["accounts"] if connected.get(a["connection"]) == (a["address"], sub[:80]) and a["address"] != lab["seat"]]


_LAB = "SELECT facts, heard_at FROM meeting_lab WHERE tenant_id = %s"


def _heard(conn, tenant_id: str, now: datetime) -> tuple:
    """(what the broker can do or None, why not)."""
    row = conn.execute(_LAB, (tenant_id,)).fetchone()
    if row is None:
        return None, ("no_lab", NO_LAB)
    if now - row[1] > timedelta(seconds=LAB_QUIET_SECONDS):
        return None, ("lab_quiet", QUIET)
    if not row[0]["act"]:
        return None, ("act_off", ACT_OFF)
    return row[0], None


def view(conn, tenant_id: str, sub: str, role: str, name_of, now: datetime) -> dict:
    """What the New meeting sheet may offer this person. `can: false` says
    why (`why`, `say`), and nothing of the company's accounts. `name_of(who)`
    is a person's name in the company, None for one who left it."""
    def no(why: str, say: str) -> dict:
        return {"can": False, "why": why, "say": say}

    if role != "owner":
        return no("owners_only", OWNERS_ONLY)
    lab, why = _heard(conn, tenant_id, now)
    if lab is None:
        return no(*why)
    connected = connected_by(conn, tenant_id)
    mine = own_accounts(lab, connected, sub)
    if not mine:
        return no("not_connected", NOT_CONNECTED)
    if not any(a["marked"] for a in mine):
        return no("not_marked", NOT_MARKED)
    mine = [a for a in mine if a["marked"]]
    # A founder's own account first, the company's default one after it.
    mine.sort(key=lambda a: (a["connection"] == "google", a["connection"]))
    taken, people = {a["address"] for a in mine} | {lab["seat"]}, []
    others = [{"name": name_of(who), "address": address} for _connection, (address, who) in sorted(connected.items()) if who != sub[:80]]
    for person in lab["people"] + others:
        if person["name"] and person["address"] not in taken:
            taken.add(person["address"])
            people.append({"name": person["name"], "address": person["address"]})
    return {"can": True, "why": None, "say": None, "accounts": [a["address"] for a in mine], "seat": bool(lab["seat"]), "time_zone": lab["time_zone"],
            "own_domains": lab["own_domains"], "own_addresses": lab["own_addresses"], "outside": lab["outside"], "people": people,
            "minutes": {"meeting": list(MEETING_MINUTES), "times": list(SLOT_MINUTES)}, "max_guests": MAX_GUESTS}


# ------------------------------------------------------------------ the asks

# Each read's SQL is written out whole, its columns in `_row`'s order (control#4430): only bound parameters reach a query.
_BY_KEY = ("SELECT id, kind, given_by, given_at, digest, record, sig, state, line, result, updated_at FROM meeting_request "
           "WHERE tenant_id = %s AND key = %s")
_BY_ID = ("SELECT id, kind, given_by, given_at, digest, record, sig, state, line, result, updated_at FROM meeting_request "
          "WHERE tenant_id = %s AND id = %s")
_RECENT = ("SELECT id, kind, given_by, given_at, digest, record, sig, state, line, result, updated_at FROM meeting_request "
           "WHERE tenant_id = %s AND given_by = %s AND given_at > %s ORDER BY given_at DESC")
_OPEN = ("SELECT id, kind, given_by, given_at, digest, record, sig, state, line, result, updated_at FROM meeting_request "
         "WHERE tenant_id = %s AND state IN ('queued', 'carried') AND given_at > %s ORDER BY given_at")


def _row(r) -> dict:
    return {"id": r[0], "kind": r[1], "given_by": r[2], "given_at": r[3], "digest": r[4], "record": r[5], "sig": r[6], "state": r[7], "line": r[8],
            "result": r[9], "updated_at": r[10]}


def _lapsed(row: dict, now: datetime) -> bool:
    return row["state"] in ("queued", "carried") and row["given_at"] <= now - timedelta(seconds=LIVE_SECONDS[row["kind"]])


def _answer(row: dict, status: str, now: datetime) -> dict:
    """An ask as its asker sees it: a lapsed one as `refused`, saying whether
    anything may have been made."""
    state, line = row["state"], row["line"]
    if _lapsed(row, now):
        state, line = "refused", UNSAID if row["kind"] == "meeting" and row["state"] == "carried" else LAPSED
    return {"status": status, "request_id": row["id"], "kind": row["kind"], "state": state, "line": line, "say": SAY[row["kind"]],
            "account": row["record"]["account"], "ask": row["record"]["ask"], "result": row["result"] if state == "done" else None, "at": _iso(row["given_at"])}


def _digest(data: dict) -> str:
    asked = {k: v for k, v in data.items() if k not in ("schema", "key")}
    asked["guests"] = sorted(set(asked.get("guests") or []))
    if asked.get("start"):
        asked["start"] = _iso(_time(asked["start"]))
    return hashlib.sha256(json.dumps(asked, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def ask(conn, tenant_id: str, slug: str, sub: str, role: str, data: dict, now: datetime, sign) -> tuple:
    """An owner's ask, checked by `check_ask`. `sign(record, domain)` is the
    store's signer; it raises when there is no key (the caller answers 503)."""
    def no(status: int, code: str, say: str) -> tuple:
        return status, {"error": {"code": code, "message": say}, "say": say}

    if role != "owner":
        return no(403, "owners_only", OWNERS_ONLY)
    conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant_id,))
    digest = _digest(data)
    same = conn.execute(_BY_KEY, (tenant_id, data["key"])).fetchone()
    if same is not None:
        row = _row(same)
        if row["given_by"] != sub or row["digest"] != digest:
            return no(409, "conflict", "That ask was used for another meeting: open the sheet again.")
        return 202, _answer(row, "duplicate", now)
    recent = [_row(r) for r in conn.execute(_RECENT, (tenant_id, sub, now - timedelta(seconds=LIVE_SECONDS["meeting"]))).fetchall()]
    for row in recent:
        # The same meeting asked again under a new key (the sheet sent twice, or opened again after an answer was lost) is
        # that one. A free-times read is the same only while it is under way: it is worth reading again after that.
        if row["digest"] == digest and not _lapsed(row, now) and row["state"] in (("queued", "carried", "done") if row["kind"] == "meeting" else ("queued", "carried")):
            return 202, _answer(row, "open" if row["state"] != "done" else "duplicate", now)
    if sum(1 for row in recent if row["state"] in ("queued", "carried") and not _lapsed(row, now)) >= MAX_OPEN:
        return no(429, "too_many_open", "Your last asks are still being carried out: wait a moment.")
    lab, why = _heard(conn, tenant_id, now)
    if lab is None:
        return no(409, *why)
    account = next((a for a in own_accounts(lab, connected_by(conn, tenant_id), sub) if a["address"] == data["account"]), None)
    if account is None:
        return no(403, "not_your_account", "That isn't a Google account you connected for this company yourself: a meeting goes on your own calendar.")
    if not account["marked"]:
        return no(409, "not_marked", NOT_MARKED)
    conn.execute("DELETE FROM meeting_request WHERE tenant_id = %s AND kind = 'times' AND given_at < %s", (tenant_id, now - timedelta(days=KEEP_DAYS["times"])))
    conn.execute("DELETE FROM meeting_request WHERE tenant_id = %s AND given_at < %s", (tenant_id, now - timedelta(days=KEEP_DAYS["meeting"])))
    if data["kind"] == "meeting":
        start = _time(data["start"])
        asked = {"title": data["title"], "start": data["start"], "end": (start + timedelta(minutes=data["minutes"])).isoformat(),
                 "guests": sorted(set(data.get("guests") or []) - {account["address"], lab["seat"]})}
    else:
        asked = {"day": data["day"], "days": data["days"], "minutes": data["minutes"]}
    request_id, at = "mtr_" + secrets.token_hex(12), now.replace(microsecond=0)
    record = {"v": 1, "tenant": slug, "request_id": request_id, "kind": data["kind"], "given_by": sub, "role": role, "given_at": _iso(at),
              "expires_at": _iso(at + timedelta(seconds=LIVE_SECONDS[data["kind"]])), "connection": account["connection"], "account": account["address"],
              "ask": asked}
    sig = sign(record, MEETING_REQUEST_DOMAIN)
    conn.execute("INSERT INTO meeting_request (tenant_id, id, key, kind, given_by, given_at, digest, record, sig, state, updated_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s)",
                 (tenant_id, request_id, data["key"], data["kind"], sub, at, digest, _json(record), sig, at))
    row = {"id": request_id, "kind": data["kind"], "given_by": sub, "given_at": at, "digest": digest, "record": record, "sig": sig, "state": "queued",
           "line": None, "result": None, "updated_at": at}
    return 202, _answer(row, "queued", now)


def get(conn, tenant_id: str, request_id: str, sub: str, now: datetime) -> dict | None:
    """One ask, to the person who asked it alone: it names their guests."""
    r = conn.execute(_BY_ID, (tenant_id, request_id)).fetchone()
    if r is None or r[2] != sub:
        return None
    row = _row(r)
    return _answer(row, row["state"], now)


def take(conn, tenant_id: str, data, now: datetime) -> tuple:
    """The broker says what it can do and gets the asks under way, oldest
    first: one it took and never finished is among them, since it can ask
    Google what became of it."""
    if not isinstance(data, dict) or set(data) != {"schema", "lab"} or data["schema"] != 1 or not check_lab(data["lab"]):
        return 400, {"error": {"code": "bad_request", "message": "{schema: 1, lab}"}}
    conn.execute("INSERT INTO meeting_lab (tenant_id, facts, heard_at) VALUES (%s, %s, %s) "
                 "ON CONFLICT (tenant_id) DO UPDATE SET facts = EXCLUDED.facts, heard_at = EXCLUDED.heard_at", (tenant_id, _json(data["lab"]), now))
    rows = [_row(r) for r in conn.execute(_OPEN, (tenant_id, now - timedelta(seconds=LIVE_SECONDS["meeting"]))).fetchall()]
    return 200, {"requests": [{"request_id": row["id"], "kind": row["kind"], "state": row["state"], "record": row["record"], "sig": row["sig"]}
                              for row in rows if not _lapsed(row, now)]}


def set_state(conn, tenant_id: str, request_id: str, data, now: datetime) -> tuple:
    """The broker says how an ask went: `carried` before it acts, then `done`
    with the result, or `refused` with a plain line. (status, answer, the row
    when a meeting was made just now, for its event)."""
    def bad(message: str) -> tuple:
        return 400, {"error": {"code": "bad_request", "message": message}}, None

    if not isinstance(data, dict) or set(data) - {"schema", "state", "line", "result"} or data.get("schema") != 1 or data.get("state") not in STATES[1:]:
        return bad("{schema: 1, state: carried|done|refused, line, result}")
    if not isinstance(data.get("line"), str) or not _LINE_RE.fullmatch(data["line"]):
        return bad("a line of 1 to 200 printable characters")
    conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant_id,))
    r = conn.execute(_BY_ID, (tenant_id, request_id)).fetchone()
    if r is None:
        return 404, {"error": {"code": "not_found", "message": "no such request"}}, None
    row, state, result = _row(r), data["state"], data.get("result")
    if (result is not None) != (state == "done") or (state == "done" and not (_made_ok if row["kind"] == "meeting" else _slots_ok)(result)):
        return bad("a result with done, of the ask's own shape, and with nothing else")
    if row["state"] not in ("queued", "carried"):
        return 409, {"error": {"code": "conflict", "message": f"a request that is {row['state']} cannot become {state}"}}, None
    conn.execute("UPDATE meeting_request SET state = %s, line = %s, result = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                 (state, data["line"], _json(result) if result is not None else None, now, tenant_id, request_id))
    made = {**row, "state": state, "result": result} if state == "done" and row["kind"] == "meeting" else None
    return 200, {"request_id": request_id, "state": state}, made


def record_made(store, conn, tenant, made: dict, clean, now: datetime) -> None:
    """The meeting on the company's calendar session, by the person who made
    it: when it is, on whose calendar, its link in Google Calendar and how
    many are on it. Never a guest's address, nor the call's own link."""
    ask_, result = made["record"]["ask"], made["result"]
    payload = {"title": clean(ask_["title"])[:200] or "(no title)", "start": _iso(_time(ask_["start"])), "end": _iso(_time(ask_["end"])),
               "account": made["record"]["account"], "url": result["url"], "people": result["people"], "seat": result["seat"],
               "guests_waiting": result["guests_waiting"], "request_id": made["id"]}
    session_id = store.ensure_session(conn, tenant, calendar_feed.ANCHOR, "calendar", "Calendar", "calendar", now)
    store._store_event(conn, tenant, session_id, store._next_seq(conn, tenant, session_id), "meeting.made", f"meeting/{made['id']}", payload, now,
                       actor={"kind": "person", "id": made["given_by"][:80]})
