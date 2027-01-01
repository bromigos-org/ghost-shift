"""VECTOR's rounds, the store's side (docs/sessions.md, "VECTOR's rounds").

VECTOR, always on in the lab, looks at what is stuck in each company it
belongs to, asks the part that owns it to move it, checks that it moved, and
writes down what it did and why. Here: what it may see, its asks, its record
and the owner's switch. Part of the session store's image, beside
sessions.py; nothing of it at import.

On the writers' port, with VECTOR's own key (the writer profile `rounds`,
one company each; nothing else holds it):

    GET  /v1/rounds         {"mode", "company", "goals", "flow", "stuck",
                            "asks", "open_starts"}: counts, and per stuck
                            thing its reference, where it stands and for
                            how long; the newest asks, and how many start
                            asks are open, every one counted.
                            Never a title or a ticket's words: those are
                            other people's text, and a model reads this.
    POST /v1/rounds/asks    {"schema": 1, "move", "ref", "place"}
    POST /v1/rounds/record  {"schema": 1, "key", "kind", "line", "ref"?,
                            "ask"?, "model"?}

and with the company's own Lead's or tick's key, who carry them out:

    GET  /v1/vector/asks            the open asks for this key's part: the
                                    Lead's are `unstick` and `decide`; the
                                    tick, which starts tickets and lists for
                                    the Lead what it may move, reads all
    POST /v1/vector/asks/{id}/done  {"schema": 1, "result": "done"|"refused",
                                    "line"}

On the people's port `GET /v1/t/{t}/vector` (any member) reads the record,
and `POST /v1/t/{t}/vector/switch` (an owner, in person) turns it off and on.

An ask says "this one now" and nothing more. Whoever carries it out does so
under its own ordinary rules, so an ask that should not have been made costs
one early look. What stops a loop is not a number: one open ask per
reference, and never the same move twice for something that has not changed
since the last one was answered.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import keeping
import overview
import sources
import stats
import tracker

if TYPE_CHECKING:
    from sessions import Store, Tenant, Writer, WriterPort

MODES = ("off", "watch", "on")
MOVES = ("start", "unstick", "decide")
# Whose asks each key reads and answers. The tick starts tickets, and is the one that knows whether the Lead is offered a
# thing at all: an ask about something the Lead can't move is answered by the tick, with why.
MOVES_OF = {"relay": MOVES, "lead": ("unstick", "decide")}
PART_OF = {"relay": "tick", "lead": "lead"}
KINDS = ("round", "saw", "asked", "moved", "not_moved", "choice")
REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
ASK_RE = re.compile(r"vra_[0-9a-f]{24}")
DONE_RE = re.compile(r"/v1/vector/asks/(vra_[0-9a-f]{24})/done")
KEY_RE = re.compile(r"[0-9a-f]{32}")
CARD_RE = re.compile(r"[A-Za-z0-9-]{1,39}/([A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8})")
MODEL_RE = re.compile(r"[a-z0-9][a-z0-9._/:-]{0,79}")
# Labels said to VECTOR beside an item: these words whole, never what someone may have written after a prefix.
LABEL_RE = re.compile(r"queued|for:lead|this-first|not-now|agent-filed|handoff|goal:(?:[OG][1-9][0-9]?|upkeep|none)|impact:(?:big|some|little)|size:[SML]"
                      r"|suggested:(?:urgent|high|medium|low)|shipping:(?:merge|pin|roll|publish|check)")
MAY_ROUNDS, MAY_FOR = 2, timedelta(hours=3)                 # whole rounds without a new list, and the hours, one of what the Lead may move stands
MAY_KNOWN = timedelta(days=7)                               # a company whose ticks said none for so long is one whose ticks never say it
STOPPED_LANES = ("blocked", "failed", "lead", "paused")     # a ghost's work that stopped and is not a person's to move
EXPIRES = timedelta(hours=24)
KEEP = timedelta(days=90)
MAX_STUCK = 40          # of each kind; the counts are of all
LEAD_READS = 3.0          # hours: the Lead reads its whole list every round, so what came to it since is counted and not offered
TOLD_WITHIN = timedelta(hours=3)    # a ticket says what the Lead decided within this, two or three ticks; after it, it is counted
BUS_KNOWS = timedelta(days=1)       # how far back the bus is asked whether a ticket closed: long before that a tick has said it
FORGE_ISSUE_RE = re.compile(r"^forge/([^/]+/[^/]+)/issue/([0-9]+)$")     # an issue on the lab's forge, as the bus names it
MAX_SHOWN = 100
MAX_FOLDED = 1000       # what it saw thing by thing, over all the rounds of one page
MAX_BODY = 4096
ROUTES = {"/v1/rounds": "GET", "/v1/rounds/asks": "POST", "/v1/rounds/record": "POST", "/v1/vector/asks": "GET"}
WRITERS = {"/v1/rounds": ("rounds",), "/v1/rounds/asks": ("rounds",), "/v1/rounds/record": ("rounds",), "/v1/vector/asks": ("lead", "relay"),
           "/v1/vector/asks/{id}/done": ("lead", "relay")}


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _mode(conn, tenant: Tenant) -> str:
    """Off when an owner said so, else what the configuration says."""
    row = conn.execute('SELECT "off" FROM vector_switch WHERE tenant_id = %s', (tenant.id,)).fetchone()
    return "off" if row and row[0] else tenant.rounds


def _close(conn, tenant_id: str, state: str, by: str, now: datetime, older: datetime | None = None) -> list:
    """[(reference, move)] of what it closed."""
    return conn.execute("UPDATE vector_ask SET state = %s, closed_by = %s, closed_at = %s WHERE tenant_id = %s AND state = 'open' "
                        "AND (%s::timestamptz IS NULL OR asked_at < %s) RETURNING ref, move", (state, by, now, tenant_id, older, older)).fetchall()


def _hold(conn, tenant: Tenant, change: bool = False) -> None:
    """Held to the end of the transaction: an owner's switch waits for what is
    being written, and whatever comes after it reads the new word."""
    conn.execute(f"SELECT pg_advisory_xact_lock{'' if change else '_shared'}(hashtextextended(%s, 0))", (f"{tenant.id}/vector_switch",))


def _settle(conn, tenant: Tenant, now: datetime, told: list) -> str:
    """The mode now, with the asks nobody may carry out any more closed and
    the record's lines past their time gone. `told` takes what was closed and
    why, `(reference, move, reason)`, for the store's log (`_tell`)."""
    _hold(conn, tenant)
    mode = _mode(conn, tenant)
    if mode != "on":
        told += [(*one, "vector_is_not_on") for one in _close(conn, tenant.id, "switched_off", "store", now)]
    told += [(*one, "nobody_took_it_in_a_day") for one in _close(conn, tenant.id, "expired", "store", now, now - EXPIRES)]
    conn.execute("DELETE FROM vector_record WHERE tenant_id = %s AND at < %s", (tenant.id, now - KEEP))
    return mode


# ----------------------------------------------------------- what is stuck

def _digest(found: dict) -> str:
    return hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()


def _item_stands(record: dict) -> dict:
    """What moves when an item moves: its state, its labels, its intake."""
    return {"group": record.get("group"), "state": record.get("state"), "labels": sorted(map(str, record.get("labels") or [])),
            "intake": record.get("intake")}


def _session_stands(lane, attempt) -> dict:
    return {"lane": lane, "attempt": attempt}


def _items(conn, tenant: Tenant, hidden: frozenset, ref: str | None = None) -> list:
    """[(record, updated)] of the company's tracker, never an owners-only one."""
    rows = conn.execute("SELECT record, session_id, updated_at FROM tracker_entry WHERE tenant_id = %s AND what = 'item' AND removed_at IS NULL "
                        "AND (%s::text IS NULL OR record->>'ref' = %s) ORDER BY updated_at", (tenant.id, ref, ref)).fetchall()
    return [(record or {}, updated) for record, session_id, updated in rows if session_id not in hidden]


def _closed_tickets(conn, tenant: Tenant, now: datetime) -> frozenset:
    """The tickets (`org/repo#12`) the event bus last heard were closed (docs/events.md): the feed says so only with the next
    tick. 2026-12-23: six of 40 cards VECTOR would have asked about had closed 14 minutes before."""
    last = conn.execute("SELECT DISTINCT ON (payload->>'subject') payload->>'subject', payload->'facts' FROM event WHERE tenant_id = %s AND type = %s "
                        "AND occurred_at > %s AND payload->>'source' IN ('github', 'forge') AND split_part(payload->>'type', '.', 1) IN ('issues', 'issue') "
                        "ORDER BY payload->>'subject', occurred_at DESC, tenant_seq DESC", (tenant.id, sources.EVENT_TYPE, now - BUS_KNOWS)).fetchall()
    return frozenset(FORGE_ISSUE_RE.sub(r"\1#\2", subject) for subject, facts in last
                     if any(fact.get("name") == "state" and fact.get("value") == "closed" for fact in facts or [] if isinstance(fact, dict)))


def _sessions(conn, tenant: Tenant, hidden: frozenset, closed: frozenset, short: int | None = None) -> list:
    """[(GS number, lane, attempts, updated)] of the open fleet sessions the fleet still carries. One whose ticket
    closed elsewhere stays open here in its last lane: nothing of it can move, as the board says too. Nor can anything of
    one whose newest ticket is among the `closed`."""
    fed = keeping.carried(conn, tenant.id)
    rows = conn.execute("SELECT s.id, s.short_id, s.snapshot->>'lane', (SELECT count(*) FROM attempt a WHERE a.tenant_id = s.tenant_id "
                        "AND a.session_id = s.id), s.updated_at FROM session s WHERE s.tenant_id = %s AND s.kind = 'fleet_task' AND s.closed_at IS NULL "
                        "AND (%s::bigint IS NULL OR s.short_id = %s) ORDER BY s.updated_at", (tenant.id, short, short)).fetchall()
    rows = [row for row in rows if row[0] not in hidden and not keeping.gone(fed, row[0], row[4])]
    over = {id_ for id_, ticket in conn.execute(
        "SELECT DISTINCT ON (entity_id) entity_id, display FROM provider_ref WHERE tenant_id = %s AND provider = 'github' AND native_kind = 'issue' "
        "AND entity_id = ANY(%s) ORDER BY entity_id, created_at DESC", (tenant.id, [row[0] for row in rows])).fetchall() if ticket in closed} if closed else ()
    return [row[1:] for row in rows if row[0] not in over]


def _lead_may(conn, tenant: Tenant, now: datetime) -> tuple:
    """(the stopped tickets the tick last said the Lead may move, does that still hold). A tick that did not look says
    nothing, and the list before stands for MAY_ROUNDS whole rounds. (None, True) from a company whose ticks never say it:
    the lane alone decides there, as before 2026-12-23.

    What the Lead moved after that list was written is off it: the tick writes each move here as it makes it (the `unstick` ledger),
    minutes before its own list comes. While a tick that made moves has not said its list yet, the one before doesn't hold:
    nothing is offered from it until the newer one is here. 2026-12-23: four of 44 asks were for tickets moved 25 minutes before."""
    row = conn.execute("SELECT occurred_at, payload->'lead_may' FROM event WHERE tenant_id = %s AND type = %s AND payload->'lead_may' IS NOT NULL "
                       "AND occurred_at > %s ORDER BY occurred_at DESC, recorded_at DESC, seq DESC LIMIT 1", (tenant.id, sources.FLEET_TICK, now - MAY_KNOWN)).fetchone()
    if row is None:
        return None, True
    since = conn.execute("SELECT count(DISTINCT payload->>'run_id') FROM event WHERE tenant_id = %s AND type = %s AND occurred_at > %s "
                         "AND payload->>'ok' = 'true'", (tenant.id, sources.FLEET_TICK, row[0])).fetchone()[0]
    moves = conn.execute("SELECT fields->>'card', run_id FROM ledger_line WHERE tenant_id = %s AND ledger = 'unstick' AND marker = 'agent-unstick' "
                         "AND written_at > %s AND writer_repo IS NOT DISTINCT FROM %s ", (tenant.id, row[0], None)).fetchall()       # the company's own lines
    said = {run for (run,) in conn.execute("SELECT payload->>'run_id' FROM event WHERE tenant_id = %s AND type = %s AND occurred_at >= %s",
                                           (tenant.id, sources.FLEET_TICK, row[0])).fetchall()}
    unsaid = any(run is not None and str(run) not in said for _card, run in moves)
    return frozenset(row[1]) - {card for card, _run in moves}, not unsaid and since <= MAY_ROUNDS and now - row[0] <= MAY_FOR


def _cards(conn, tenant: Tenant, shorts: list) -> dict:
    """{GS number: the issue its ghost works on, as `repo#12`}: the tick knows a session by nothing else."""
    out = {}
    for short, display in conn.execute(
            "SELECT DISTINCT ON (s.short_id) s.short_id, p.display FROM provider_ref p JOIN session s ON s.tenant_id = p.tenant_id AND s.id = p.entity_id "
            "WHERE p.tenant_id = %s AND s.short_id = ANY(%s) AND p.provider = 'github' AND p.native_kind = 'issue' ORDER BY s.short_id, p.created_at DESC",
            (tenant.id, shorts)).fetchall():
        found = CARD_RE.fullmatch(str(display or ""))
        if found:
            out[short] = found.group(1)
    return out


def _moves_for(record: dict) -> tuple:
    """(the moves that fit an open item, why it stands still), or ((), '')."""
    if tracker.owners_label(record) or tracker.held_back(record):
        return (), ""
    if not tracker.is_open(record):
        # A proposal still in the tracker's intake, on the Lead's lane, waits for its yes or no as one in the backlog does.
        lead = record.get("intake") == "pending" and record.get("group") not in ("completed", "cancelled") and tracker.lane_of(record) == "lead"
        return (("decide",), "waits_for_the_lead") if lead else ((), "")
    labels = {str(label) for label in record.get("labels") or []}
    if any(label.startswith("shipping:") for label in labels):
        return ("unstick",), "merged_not_live"
    if any(label.startswith("stop:") for label in labels):
        return ("unstick",), "stopped"
    if tracker.lane_of(record) == "lead" and record.get("group") != "started":
        return ("decide",), "waits_for_the_lead"
    if tracker._not_started(record):
        return ("start",), "ready_not_started" if tracker.lane_of(record) == "queued" else "in_the_backlog"
    return ("unstick",), "in_work"


def _find(conn, tenant: Tenant, hidden: frozenset, closed: frozenset, may: tuple, ref: str) -> tuple | None:
    """(the moves that fit it, its fingerprint now) of one reference, or None. A list of what the Lead may move that is too
    old to offer from closes no ask either."""
    if ref.startswith("GS-"):
        found = _sessions(conn, tenant, hidden, closed, int(ref[3:]))
        if not found:
            return None
        _short, lane, attempt, _updated = found[0]
        listed, holds = may
        fits = lane in STOPPED_LANES and (listed is None or not holds or _cards(conn, tenant, [_short]).get(_short) in listed)
        return (("unstick",) if fits else ()), _digest(_session_stands(lane, attempt))
    found = _items(conn, tenant, hidden, ref)
    return (_moves_for(found[0][0])[0], _digest(_item_stands(found[0][0]))) if found else None


def _tell(log, tenant: Tenant, told: list) -> None:
    """One log line for each ask the store closed by itself, once that is written: none ends without a word."""
    for ref, move, reason in told:
        log(event="vector_ask", decision="closed", tenant=tenant.slug, ref=ref, move=move, reason=reason)


def _unfit(conn, tenant: Tenant, hidden: frozenset, closed: frozenset, may: tuple, now: datetime, told: list, ref: str | None = None) -> None:
    """Close the open asks whose thing went on, or became a person's, since:
    nobody carries them out, and another move may be asked for."""
    for id_, move, asked in conn.execute("SELECT id, move, ref FROM vector_ask WHERE tenant_id = %s AND state = 'open' AND (%s::text IS NULL OR ref = %s)",
                                         (tenant.id, ref, ref)).fetchall():
        found = _find(conn, tenant, hidden, closed, may, asked)
        if found is None or move not in found[0]:
            if conn.execute("UPDATE vector_ask SET state = 'expired', closed_by = 'store', closed_at = %s WHERE tenant_id = %s AND id = %s AND state = 'open'",
                            (now, tenant.id, id_)).rowcount:
                told.append((asked, move, "closed_or_gone" if found is None else "another_move_fits_now" if found[0] else
                             "not_the_leads_to_move_now" if asked.startswith("GS-") else "nothing_to_ask_for_now"))


def _card(conn, tenant: Tenant, ref: str) -> dict:
    """The issue a ghost's session works on (`_cards`), beside its ask."""
    card = _cards(conn, tenant, [int(ref[3:])]).get(int(ref[3:])) if ref.startswith("GS-") else None
    return {"card": card} if card else {}


def _age(now: datetime, since: datetime) -> float:
    return round(max(0.0, (now - since).total_seconds()) / 3600, 1)


def _reading(conn, tenant: Tenant, hidden: frozenset, closed: frozenset, may: tuple, now: datetime) -> tuple:
    """(flow, stuck): counts of everything, and the longest-standing of each kind."""
    items, said = _items(conn, tenant, hidden), tracker.next_said(conn, tenant.id)
    told, decided = tracker.last_passes(conn, tenant.id)
    counts: dict = {}
    stuck: dict = {}
    order: dict = {}
    for record, updated in items:
        moves, why = _moves_for(record)
        if not moves:
            if tracker.is_open(record) and tracker.owners_label(record):
                counts["waits_for_an_owner"] = counts.get("waits_for_an_owner", 0) + 1
            continue
        ref = record.get("ref")
        if why == "in_the_backlog" and ref in said:
            why = "ready_not_started"               # decision-ready by grooming's word, which no label of it says
        if why == "waits_for_the_lead" and ref in decided:
            # The Lead has decided it, so it isn't asked again: the tick tells the ticket. One not told in time is counted, so
            # that an update that was lost shows.
            if now - datetime.fromisoformat(decided[ref].replace("Z", "+00:00")) > TOLD_WITHIN:
                counts["decided_not_told"] = counts.get("decided_not_told", 0) + 1
            continue
        counts[why] = counts.get(why, 0) + 1
        if why == "waits_for_the_lead" and _age(now, updated) < LEAD_READS and "this-first" not in (record.get("labels") or ()):
            continue
        # What is merged goes live with its next release or pin: no ask hurries that, so it is counted and not offered.
        if why in ("in_the_backlog", "in_work", "merged_not_live") or not isinstance(ref, str) or not REF_RE.fullmatch(ref):
            continue
        if why == "ready_not_started" and ref not in said and ref.rsplit("-", 1)[0] in told and "this-first" not in (record.get("labels") or ()):
            continue                        # counted; the tick says a free place would not start it, or not among its next twenty
        labels = sorted(str(label) for label in record.get("labels") or [] if LABEL_RE.fullmatch(str(label)))
        order[ref] = said.get(ref, (tracker.MAX_NEXT, None))[0] if why == "ready_not_started" else 0
        stuck.setdefault(why, []).append({"ref": ref, "why": why, "moves": list(moves), "hours": _age(now, updated), "labels": labels,
                                          "priority": record.get("priority") if record.get("priority") in tracker.PRIORITIES else None})
    ghosts = [row for row in _sessions(conn, tenant, hidden, closed) if row[1] in STOPPED_LANES]
    (listed_may, holds), cards = may, _cards(conn, tenant, [row[0] for row in ghosts])
    for short, lane, attempt, updated in ghosts:
        counts["ghost_stopped"] = counts.get("ghost_stopped", 0) + 1
        # Counted, and offered only while the tick says the Lead may move it.
        if listed_may is None or holds and cards.get(short) in listed_may:
            stuck.setdefault("ghost_stopped", []).append({"ref": f"GS-{short}", "why": "ghost_stopped", "moves": ["unstick"], "hours": _age(now, updated),
                                                          "lane": lane, "tries": attempt or 0})
    listed = [row for rows in stuck.values() for row in sorted(rows, key=lambda r: ("this-first" not in r.get("labels", ()), order.get(r["ref"], 0), -r["hours"]))[:MAX_STUCK]]
    fleet = stats._fleet(conn, tenant, now)
    return {"counts": counts, "slots": fleet["slots"], "slots_as_of": fleet["as_of"], "slots_age_s": fleet["age_s"]}, listed


def _asks(conn, tenant: Tenant, hidden: frozenset, closed: frozenset, words: bool, limit: int = MAX_SHOWN) -> list:
    """The latest asks, each with whether the thing has changed since. `words`:
    with what the Lead or the tick said of it, for a person; never for VECTOR,
    whose model would read a ticket's words in it."""
    out = []
    now_at = {record.get("ref"): _digest(_item_stands(record)) for record, _at in _items(conn, tenant, hidden)}
    now_at.update({f"GS-{short}": _digest(_session_stands(lane, tries)) for short, lane, tries, _at in _sessions(conn, tenant, hidden, closed)})
    for id_, move, ref, place, before, asked, state, line, closed_by, closed in conn.execute(
            "SELECT id, move, ref, place, before, asked_at, state, line, closed_by, closed_at FROM vector_ask WHERE tenant_id = %s "
            "ORDER BY asked_at DESC, id LIMIT %s", (tenant.id, limit)).fetchall():
        out.append({"id": id_, "move": move, "ref": ref, "place": place, "asked_at": _iso(asked), "state": state, **({"line": line} if words else {}),
                    "closed_by": closed_by, "closed_at": _iso(closed), "moved": now_at.get(ref) != before})
    return out


def _open_starts(conn, tenant: Tenant) -> int:
    """How many start asks are open in the company, all of them: `asks` lists only the newest MAX_SHOWN, and a start
    still open behind them holds its slot as much as one in the list (control#5519)."""
    return conn.execute("SELECT count(*) FROM vector_ask WHERE tenant_id = %s AND state = 'open' AND move = 'start'", (tenant.id,)).fetchone()[0]


# ------------------------------------------------------- the writers' port

def handle(port: WriterPort, writer: Writer, tenant: Tenant, method: str, path: str, query: str, body: bytes, now: datetime | None = None) -> tuple:
    from sessions import BAD_REQUEST, SCHEMA, json_object

    now = now or datetime.now(timezone.utc)
    if query or (method == "GET" and body):
        return BAD_REQUEST
    data = None
    if method == "POST":
        try:
            data = json_object(body)
        except ValueError:
            return BAD_REQUEST
        if data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool):
            return BAD_REQUEST

    def say(what: str, decision: str, **more) -> None:
        port.log(event=what, decision=decision, writer=writer.name, tenant=tenant.slug, **({"by": "vector"} if writer.profile == "rounds" else {}), **more)

    told: list = []
    answer = _handle(port, writer, tenant, method, path, data, now, told, say)
    _tell(port.log, tenant, told)
    return answer


def _handle(port: WriterPort, writer: Writer, tenant: Tenant, method: str, path: str, data: dict | None, now: datetime, told: list, say) -> tuple:
    from sessions import BAD_REQUEST, NOT_FOUND, SCHEMA, as_tenant, error, redact

    goals = port.store.goals(tenant) if path == "/v1/rounds" else None
    with port.store.pool.connection() as conn, conn.transaction():
        as_tenant(conn, tenant.id)
        hidden = overview.hidden_sessions(conn, tenant.id, None)
        mode = _settle(conn, tenant, now, told)
        closed = _closed_tickets(conn, tenant, now) if path in ("/v1/rounds", "/v1/vector/asks", "/v1/rounds/asks") else frozenset()
        may = _lead_may(conn, tenant, now) if path in ("/v1/rounds", "/v1/vector/asks", "/v1/rounds/asks") else (None, True)
        if method == "GET":
            _unfit(conn, tenant, hidden, closed, may, now, told)
        if path == "/v1/rounds":
            if mode == "off":
                return 200, {"schema": SCHEMA, "mode": mode, "company": tenant.slug}
            flow, stuck = _reading(conn, tenant, hidden, closed, may, now)
            return 200, {"schema": SCHEMA, "mode": mode, "company": tenant.slug, "at": _iso(now), "goals": goals, "flow": flow, "stuck": stuck,
                         "asks": _asks(conn, tenant, hidden, closed, words=False), "open_starts": _open_starts(conn, tenant),
                         **({"builder_host": port.store.builder_hosts.view(tenant.id)} if tenant.builders_owner else {})}
        if path == "/v1/vector/asks":
            mine = MOVES_OF[writer.profile]
            rows = conn.execute("SELECT id, move, ref, place, asked_at FROM vector_ask WHERE tenant_id = %s AND state = 'open' AND move = ANY(%s) "
                                "ORDER BY place, asked_at, id", (tenant.id, list(mine))).fetchall()
            return 200, {"schema": SCHEMA, "asks": [{"id": r[0], "move": r[1], "ref": r[2], "asked_at": _iso(r[4]), **_card(conn, tenant, r[2])}
                                                    for r in rows]}
        if path == "/v1/rounds/record":
            return _write(conn, tenant, mode, data, now, redact, say)
        if path == "/v1/rounds/asks":
            if set(data) != {"schema", "move", "ref", "place"} or data["move"] not in MOVES or not isinstance(data["ref"], str) \
                    or not REF_RE.fullmatch(data["ref"]) or isinstance(data["place"], bool) or not isinstance(data["place"], int) \
                    or not 0 <= data["place"] <= 1000:
                return BAD_REQUEST
            answer = _ask(conn, tenant, hidden, closed, may, mode, data["move"], data["ref"], data["place"], now, error, told)
            say("vector_ask", answer[1].get("status") or answer[1].get("error", {}).get("code") or "refused", move=data["move"], ref=data["ref"])
            return answer
        found = DONE_RE.fullmatch(path)
        if found is None:
            return NOT_FOUND
        line = _line(data.get("line"), 300, redact)
        if set(data) != {"schema", "result", "line"} or data["result"] not in ("done", "refused") or line is None:
            return BAD_REQUEST
        row = conn.execute("UPDATE vector_ask SET state = %s, line = %s, closed_by = %s, closed_at = %s WHERE tenant_id = %s AND id = %s "
                           # It started, so the ask no longer fits and may be closed already: what came of it is still taken.
                           "AND (state = 'open' OR (state = 'expired' AND closed_by = 'store')) AND move = ANY(%s) RETURNING ref, move", (data["result"], line, PART_OF[writer.profile], now, tenant.id, found.group(1),
                                                                      list(MOVES_OF[writer.profile]))).fetchone()
        if row is None:
            return NOT_FOUND
        say("vector_ask", data["result"], ref=row[0], move=row[1])
        return 200, {"schema": SCHEMA, "status": data["result"]}


def _line(value, limit: int, redact) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > limit * 4:
        return None
    line = "".join(ch if ch.isprintable() else " " for ch in redact(value))
    return " ".join(line.split())[:limit].strip() or None


def _ask(conn, tenant: Tenant, hidden: frozenset, closed: frozenset, may: tuple, mode: str, move: str, ref: str, place: int, now: datetime, error,
         told: list) -> tuple:
    if mode != "on":
        return 409, error("not_on", "VECTOR only watches here now")
    # One ask at a time per reference, however many rounds ask at once.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{tenant.id}/vector_ask/{ref}",))
    _unfit(conn, tenant, hidden, closed, may, now, told, ref)
    row = conn.execute("SELECT id, move FROM vector_ask WHERE tenant_id = %s AND ref = %s AND state = 'open'", (tenant.id, ref)).fetchone()
    if row:
        if row[1] != move:
            return 409, error("asked_already", "another ask about it is open")
        conn.execute("UPDATE vector_ask SET place = %s WHERE tenant_id = %s AND id = %s", (place, tenant.id, row[0]))
        return 200, {"schema": 1, "status": "known", "id": row[0]}
    found = _find(conn, tenant, hidden, closed, may, ref)
    if found is None:
        return 404, error("not_found", "no such open ticket or session in this company")
    moves, before = found
    if move not in moves:
        return 409, error("does_not_fit", "that move does not fit where it stands")
    last = conn.execute("SELECT before FROM vector_ask WHERE tenant_id = %s AND ref = %s AND move = %s AND state IN ('done', 'refused') "
                        "ORDER BY asked_at DESC LIMIT 1", (tenant.id, ref, move)).fetchone()
    if last and last[0] == before:
        return 409, error("did_not_move", "it was asked before and has not changed since: another move, or say so in the record")
    id_ = "vra_" + secrets.token_hex(12)
    conn.execute("INSERT INTO vector_ask (tenant_id, id, move, ref, place, before, asked_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                 (tenant.id, id_, move, ref, place, before, now))
    return 200, {"schema": 1, "status": "asked", "id": id_}


def _write(conn, tenant: Tenant, mode: str, data: dict, now: datetime, redact, say) -> tuple:
    from sessions import BAD_REQUEST, SCHEMA, error

    line = _line(data.get("line"), 600, redact)
    if (set(data) - {"schema", "key", "kind", "line", "ref", "ask", "model"} or not isinstance(data.get("key"), str) or not KEY_RE.fullmatch(data["key"])
            or data.get("kind") not in KINDS or line is None
            or any(data.get(k) is not None and not (isinstance(data[k], str) and shape.fullmatch(data[k]))
                   for k, shape in (("ref", REF_RE), ("ask", ASK_RE), ("model", MODEL_RE)))):
        return BAD_REQUEST
    if mode == "off":
        return 409, error("not_on", "VECTOR is off here")
    done = conn.execute("INSERT INTO vector_record (tenant_id, key, at, kind, line, ref, ask, model, mode) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (tenant_id, key) DO NOTHING", (tenant.id, data["key"], now, data["kind"], line, data.get("ref"), data.get("ask"),
                                                                    data.get("model"), mode)).rowcount
    say("vector_record", "kept" if done else "known", kind=data["kind"])
    return 200, {"schema": SCHEMA, "status": "kept" if done else "known"}


# -------------------------------------------------------- the people's port

def view(store: Store, tenant: Tenant, role, before: int | None = None, now: datetime | None = None) -> dict:
    """What VECTOR did here, newest first, for a member: its lines with the
    ticket each is about by name, what became of its asks, and the switch.
    What it saw thing by thing (`saw`) is folded under the summary line of its
    round (`lines`), so every screen shows one line a round, also one that
    knows no fold."""
    from sessions import SCHEMA, as_tenant

    now, told = now or datetime.now(timezone.utc), []
    with store.pool.connection() as conn, conn.transaction():
        as_tenant(conn, tenant.id)
        hidden = overview.hidden_sessions(conn, tenant.id, role)
        mode = _settle(conn, tenant, now, told)
        closed = _closed_tickets(conn, tenant, now)
        _unfit(conn, tenant, overview.hidden_sessions(conn, tenant.id, None), closed, _lead_may(conn, tenant, now), now, told)
        rows = conn.execute("SELECT n, at, kind, line, ref, ask, model, mode FROM vector_record WHERE tenant_id = %s AND (%s::bigint IS NULL OR n < %s) "
                            "AND kind <> 'saw' ORDER BY n DESC LIMIT %s", (tenant.id, before, before, MAX_SHOWN)).fetchall()
        # A round's own are those written since the round before it: its summary is its last line.
        shown = sorted(r[0] for r in rows if r[2] == "round")
        folded, cut = {n: [] for n in shown}, 0          # `cut`: the lines of the rounds up to this one did not all fit
        if shown:
            since = conn.execute("SELECT coalesce(max(n), 0) FROM vector_record WHERE tenant_id = %s AND kind = 'round' AND n < %s", (tenant.id, shown[0])).fetchone()[0]
            saw = conn.execute("SELECT n, at, kind, line, ref, ask, model, mode FROM vector_record WHERE tenant_id = %s AND kind = 'saw' AND n > %s "
                               "AND n < %s ORDER BY n DESC LIMIT %s", (tenant.id, since, shown[-1], MAX_FOLDED + 1)).fetchall()
            if len(saw) > MAX_FOLDED:
                cut = shown[bisect.bisect_right(shown, saw.pop()[0])]
            for row in reversed(saw):
                folded[shown[bisect.bisect_right(shown, row[0])]].append(row)
        titles = {record["ref"]: (str(record.get("title") or "")[:200] or None, record.get("url")) for record, _at in _items(conn, tenant, hidden)
                  if isinstance(record.get("ref"), str)}
        switch = conn.execute('SELECT "off", at FROM vector_switch WHERE tenant_id = %s', (tenant.id,)).fetchone()
        asks = [{**ask, "title": titles.get(ask["ref"], (None, None))[0]} for ask in _asks(conn, tenant, hidden, closed, words=True)]
    _tell(store.log, tenant, told)

    def said(r) -> dict:
        title, link = titles.get(r[4], (None, None))
        return {"n": r[0], "at": _iso(r[1]), "kind": r[2], "line": r[3], "ref": r[4], "title": title, "link": link, "ask": r[5], "model": r[6], "mode": r[7]}

    return {"schema": SCHEMA, "by": "vector", "by_words": "VECTOR", "mode": mode, "may_be": tenant.rounds,
            "off_by_an_owner": bool(switch and switch[0]), "switched_at": _iso(switch[1]) if switch else None,
            "record": [{**said(r), **({"lines": [said(line) for line in folded[r[0]]], "lines_cut": r[0] <= cut} if r[0] in folded else {})} for r in rows],
            "asks": asks, "next": rows[-1][0] if len(rows) == MAX_SHOWN else None}


def switch(store: Store, tenant: Tenant, sub: str, off: bool, now: datetime | None = None) -> dict:
    """An owner turns VECTOR's rounds off or back on; off closes its open asks."""
    from sessions import SCHEMA, as_tenant

    now, told = now or datetime.now(timezone.utc), []
    with store.pool.connection() as conn, conn.transaction():
        as_tenant(conn, tenant.id)
        _hold(conn, tenant, change=True)
        conn.execute('INSERT INTO vector_switch (tenant_id, "off", sub, at) VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id) DO UPDATE SET '
                     '"off" = EXCLUDED."off", sub = EXCLUDED.sub, at = EXCLUDED.at', (tenant.id, off, sub, now))
        closed = _close(conn, tenant.id, "switched_off", "owner", now) if off else []
        told += [(*one, "an_owner_switched_vector_off") for one in closed]
        mode = _settle(conn, tenant, now, told)
    _tell(store.log, tenant, told)
    return {"schema": SCHEMA, "mode": mode, "asks_closed": len(closed)}
