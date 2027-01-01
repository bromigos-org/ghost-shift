"""The card keeper in the store (docs/sessions.md, "The card keeper"; the tick's
side is docs/lead.md, "Keeping the cards true").

Each line of the fleet's Keeper ledger reaches the store as one
`keeper.verdict` event (adapter `keeper`), in the card's own session when it
has one (a GitHub issue's: so the verdict is on its history, who or what,
when and why) and in the company's standing session `keeper:cards` for a
tracker item's card. From those events the store serves:

* the cards a reading parked (`not_yet`): a session in the lane `not_yet`,
  and a tracker card whose newest verdict is `not_yet`, listed apart from
  Needs you;
* the owner's words for a tracker card the keeper rewrote (`owner`);
* one digest line a day for the owner: "N cards cleared for you: ...";
* the statistics: cards opened, resolved as already done, taken by
  someone else, truly the owner's, and how long a true owner card waits.

Part of the store's image, beside sessions.py. Standard library only, and
nothing of sessions.py. No projection table: the reads take the events
through the index by company, type and time (migration 010). Display only:
no decision reads any of it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

__all__ = ["TYPE", "WAITING", "WAITS_KINDS", "waiting", "waiting_line", "TYPES", "ADAPTER", "ANCHOR", "KIND", "KEY_RE", "VERDICTS", "BY", "LANES", "check_payload", "latest", "cleared", "digest_line",
           "summary"]

TYPE = "keeper.verdict"
# What the coordinator's lane waits on (docs/lead.md, "What a ticket waits
# on"): one event per tick that read some of it, in `keeper:cards`; the day's
# line unions them by ticket (each tick reads part of the lane, in turn).
WAITING = "keeper.waiting"
# Which sessions the tick's feed carried (docs/sessions.md, "Gone from the
# feed"): one event per tick, in `keeper:cards`. A Needs-you or proposed card
# the last two such events, both complete and both newer than its own state,
# did not carry is gone: its ticket changed somewhere the feed no longer
# follows, and no screen lists it as waiting on anyone (decided 2026-12-01,
# when four cards stayed as "From Plane, not started" after their tickets
# had moved on).
CARRIED = "keeper.carried"
# A day's allowance the system reached: one event per kind and
# day, in `keeper:cards`, which the store tells the founders' channel as an
# `alert` (outbound.MUST_SEE), never a silent stop.
NOTICE = "keeper.notice"
# The watchdog's stalls (agents scripts/agentlib/watchdog.py): ready work not started, grooming
# promoting nothing, stuck work growing; each once a day, in the founders' channel.
# The broker's tick keeper (agents broker/tickkeeper.py): it started the
# heartbeat again after the tick had stopped (`tick_keeper`), or the ticks start
# and fail, with the failed step and error line (`tick_failing`), or the heartbeat's
# own runs fail two or more in a row, so its restarts do not take (`heartbeat_failing`),
# or the shift doctor filed no digest for two of its periods (`doctor_silent`),
# or no tick ran on the forge for 45 minutes and the one the broker started did
# not come either (`tick_missing`, broker/tickclock.py),
# or this store took no tick for half an hour or more (`ticks_not_stored`),
# or private code stopped a public change (agents scripts/agentlib/privatecopy.py, `private_copy`);
# each once a day.
# And one line for each landing on a person's Approve on the lab forge (`person_landed`, agents
# broker/queuepod.py), keyed by the day and the commit, so each is told and none twice.
NOTICE_KINDS = ("system_proposals", "unstick_moves", "watch_starts", "watch_grooming", "watch_stuck", "tick_keeper", "tick_failing", "heartbeat_failing",
                "doctor_silent", "tick_missing", "ticks_not_stored", "person_landed", "private_copy")
NOTICE_KEY_RE = re.compile(r"keeper/notice/(system_proposals|unstick_moves|watch_starts|watch_grooming|watch_stuck|tick_keeper|tick_failing|heartbeat_failing"
                           r"|doctor_silent|tick_missing|ticks_not_stored|private_copy)"
                           r"/([0-9]{4}-[0-9]{2}-[0-9]{2})"
                           r"|keeper/notice/(person_landed)/([0-9]{4}-[0-9]{2}-[0-9]{2})/([0-9a-f]{40})")
TYPES = (TYPE, WAITING, CARRIED, NOTICE)
MAX_CARRIED = 300                  # sessions one `keeper.carried` names; a longer list comes in parts
MAX_CARRIED_PARTS = 100            # parts of one tick's list (agentlib/sessions.py `carried_event`)
CARRIED_ROUNDS = 3                 # the ticks `carried` reads: two whole ones, and one whose parts are still on their way
CARRIED_KEY_RE = re.compile(r"keeper/carried/([0-9]{8}T[0-9]{6}Z)/[0-9a-f]{64}")
_SESSION_ID = re.compile(r"ses_[a-z0-9]{26}")
WAITS_KINDS = ("pr", "issue", "pin", "date", "ticket", "owner-step", "coordinator")
WAITING_KEY_RE = re.compile(r"keeper/waiting/([0-9]{4}-[0-9]{2}-[0-9]{2})/[0-9a-f]{64}")
MAX_WAITING_LINE = 400
ADAPTER = "keeper"
ANCHOR = "keeper:cards"            # the company's standing session for tracker cards' verdicts
KIND = "keeper"                    # its session kind (migration 026)
VERDICTS = ("done", "agent", "owner", "not_yet")
BY = ("lead", "fact", "settles", "rule")   # `rule`: the owner's-lane rule (docs/lead.md, "The owner's lane")
LANES = ("coordinator", "lead", "person", "queue")   # `queue`: no one's lane, the ghosts' (docs/lead.md, "The owner's lane")
CARD = r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9}"
CARD_RE = re.compile(CARD)
TRACKER_CARD_RE = re.compile(r"[A-Z0-9]{1,12}-[0-9]{1,9}")
# `keeper/<card>/<run>/<sha256 of the line>`: one event per ledger line.
KEY_RE = re.compile(rf"keeper/({CARD})/([0-9]{{1,15}})/[0-9a-f]{{64}}")
# The keeper adapter's source keys: a verdict's, or a day's waiting line's.
SOURCE_KEY_RE = re.compile(rf"(?:{KEY_RE.pattern})|(?:{WAITING_KEY_RE.pattern})|(?:{CARRIED_KEY_RE.pattern})|(?:{NOTICE_KEY_RE.pattern})")
CARD_ANCHORS = ("github:", "lead:", "plane:")
MAX_DIGEST = 160


def check_payload(payload: dict, anchor: str, key: str, kind: str = TYPE) -> str | None:
    """What a `keeper.verdict` (or a `keeper.waiting`) must hold beyond the
    payload allowlist: the reason it is refused, in fixed words, or None."""
    if kind == NOTICE:
        found = NOTICE_KEY_RE.fullmatch(key)
        if (found is None or payload.get("kind") != (found.group(1) or found.group(3)) or payload.get("date") != (found.group(2) or found.group(4))
                or (payload.get("of") or None) != found.group(5)):
            return "keeper_notice_key_not_its_kind_and_date"
        return None if anchor == ANCHOR else "keeper_notice_in_another_session"
    if kind == CARRIED:
        found = CARRIED_KEY_RE.fullmatch(key)
        stamp = str(payload.get("at") or "")
        if found is None or found.group(1) != stamp.replace("-", "").replace(":", "")[:15] + "Z":
            return "keeper_carried_key_not_its_time"
        if anchor != ANCHOR:
            return "keeper_carried_in_another_session"
        part, parts = payload.get("part"), payload.get("parts")
        if (part is None) != (parts is None) or part is not None and not 1 <= part <= parts <= MAX_CARRIED_PARTS:
            return "keeper_carried_part_not_known"
        if not all(isinstance(s.get("id"), str) and _SESSION_ID.fullmatch(s["id"]) for s in payload.get("sessions") or []):
            return "keeper_carried_not_a_session"
        return None
    if kind == WAITING:
        found = WAITING_KEY_RE.fullmatch(key)
        if found is None or payload.get("date") != found.group(1):
            return "keeper_waiting_key_not_its_date"
        if anchor != ANCHOR:
            return "keeper_waiting_in_another_session"
        refs = [i.get("ref") for i in payload.get("items") or []] + [r.get("ref") for r in (payload.get("readied") or []) + (payload.get("closed") or [])]
        if not all(isinstance(r, str) and TRACKER_CARD_RE.fullmatch(r) for r in refs):
            return "keeper_waiting_not_a_ticket"
        return None
    found = KEY_RE.fullmatch(key)
    card = payload.get("card")
    if found is None or card != found.group(1):
        return "keeper_key_names_another_card"
    verdict, lane, evidence = payload.get("verdict"), payload.get("lane"), payload.get("evidence")
    if verdict not in VERDICTS or payload.get("by") not in BY:
        return "keeper_verdict_not_known"
    if (verdict == "done") != bool(evidence) or (evidence and not CARD_RE.fullmatch(evidence)):
        return "keeper_done_needs_its_evidence"
    if (verdict == "agent") != bool(lane) or (lane and lane not in LANES):
        return "keeper_agent_needs_its_lane"
    tracker = bool(TRACKER_CARD_RE.fullmatch(card))
    if tracker != (anchor == ANCHOR) or (not tracker and not anchor.startswith(CARD_ANCHORS)):
        return "keeper_verdict_in_another_session"
    return None


def carried(conn, tenant_id: str) -> list:
    """The last two ticks' whole lists of carried sessions, newest first:
    [{at, complete, ids}] (docs/sessions.md, "Gone from the feed"). A list
    comes in one event or in parts, all of the tick's own time; one with a
    part missing (on its way, or its run ended) counts for nothing but this:
    a session it does name is carried. So is one a person has an open
    question on, whatever the feed says: it leaves once that is settled."""
    rows = conn.execute("SELECT e.payload, e.occurred_at FROM event e WHERE e.tenant_id = %s AND e.type = %s AND e.occurred_at IN "
                        "(SELECT DISTINCT n.occurred_at FROM event n WHERE n.tenant_id = %s AND n.type = %s ORDER BY n.occurred_at DESC LIMIT %s) "
                        "ORDER BY e.occurred_at DESC, e.seq DESC", (tenant_id, CARRIED, tenant_id, CARRIED, CARRIED_ROUNDS)).fetchall()
    asked = {row[0] for row in conn.execute("SELECT DISTINCT session_id FROM request WHERE tenant_id = %s AND state = 'open'", (tenant_id,)).fetchall()}
    return [{**found, "ids": found["ids"] | asked} for found in whole([(payload or {}, at) for payload, at in rows])]


def whole(rows: list) -> list:
    """`carried`'s answer from its rows, newest first: [(payload, at)]."""
    rounds: dict = {}
    for payload, at in rows:
        rounds.setdefault(at, []).append(payload)
    out, named = [], set()
    for at in sorted(rounds, reverse=True):
        parts = rounds[at]
        ids = {s.get("id") for payload in parts for s in payload.get("sessions") or []}
        of = {payload.get("parts") or 1 for payload in parts}
        if len(of) != 1 or {payload.get("part") or 1 for payload in parts} != set(range(1, max(of) + 1)):
            named |= ids
            continue
        out.append({"at": at, "complete": all(bool(payload.get("complete")) for payload in parts), "ids": ids | named})
    return out[:2]


def gone(found: list, session_id: str, changed) -> bool:
    """Is this card gone from the feed: the last two carried events are
    complete, both newer than its own last state (`changed`), and neither
    carried it? Fewer than two, or one incomplete, says nothing."""
    if len(found) < 2 or not all(f["complete"] for f in found) or changed is None:
        return False
    return all(f["at"] > changed and session_id not in f["ids"] for f in found)


def waiting(conn, tenant_id: str, now: datetime) -> dict:
    """What the coordinator's lane waits on, from the last day's
    `keeper.waiting` events: each ticket's newest reading, but those the
    system handed back or closed since; and what it handed back and closed
    by itself in that day. {items: [{ref, kind, line, since}], readied, closed}."""
    rows = conn.execute("SELECT e.payload, e.occurred_at FROM event e WHERE e.tenant_id = %s AND e.type = %s AND e.occurred_at >= %s "
                        "ORDER BY e.occurred_at, e.seq", (tenant_id, WAITING, now - timedelta(days=1))).fetchall()
    items, readied, closed = {}, {}, {}
    for payload, at in rows:
        payload = payload or {}
        for item in payload.get("items") or []:
            if isinstance(item.get("ref"), str):
                items[item["ref"]] = {"ref": item["ref"], "kind": item.get("kind"), "line": item.get("line"), "since": item.get("since"), "at": at}
        for name, into in (("readied", readied), ("closed", closed)):
            for entry in payload.get(name) or []:
                if isinstance(entry.get("ref"), str):
                    into[entry["ref"]] = at
    gone = {**readied, **closed}
    left = [i for i in items.values() if not (i["ref"] in gone and gone[i["ref"]] >= i["at"])]
    return {"items": sorted(left, key=lambda i: (str(i.get("since") or ""), i["ref"])), "readied": sorted(readied), "closed": sorted(closed)}


CODE_KINDS = ("pr", "issue", "pin", "date", "ticket")      # a line code checks every tick: parked, nobody's to decide
_GROUPS = (("a check code makes", CODE_KINDS), ("the owner's step", ("owner-step",)),
           ("a builder with lab access", ("coordinator",)))


def parked(found: dict) -> dict:
    """{ref: line} for the tickets of `waiting` whose newest reading waits on
    a line code checks every tick (another ticket done, a pull request
    merged, a pin, a date): parked, starting by themselves when it holds,
    so no one's to decide (decided 2026-12-01: eleven such tickets were
    counted as the coordinator's)."""
    return {i["ref"]: i.get("line") or i.get("kind") or "" for i in found.get("items") or [] if i.get("kind") in CODE_KINDS}


def waiting_line(found: dict, now: datetime) -> str | None:
    """The day's line on the coordinator's lane: how many wait, on what,
    each group's oldest first ("the owner's step" and "a builder with lab
    access" apart, so they are seen to shrink), and what the system handed
    back or closed by itself. None for nothing to say."""
    items = found.get("items") or []
    if not items and not found.get("readied") and not found.get("closed"):
        return None
    parts, parked_part = [], ""
    for words, kinds in _GROUPS:
        group = [i for i in items if i.get("kind") in kinds]
        if not group:
            continue
        oldest = group[0]
        since = oldest.get("since")
        days = ""
        try:
            days = f", {max(0, (now - datetime.fromisoformat(str(since).replace('Z', '+00:00'))).days)} days" if since else ""
        except ValueError:
            days = ""
        part = f"{len(group)} on {words} (oldest {oldest['ref']}: {oldest.get('line') or oldest.get('kind')}{days})"
        if kinds == CODE_KINDS:
            parked_part = f"Parked, starting by themselves: {part}. "
        else:
            parts.append(part)
    text = parked_part + ("On the coordinator's lane: " + "; ".join(parts) if parts else "Nothing waits on the coordinator's lane")
    text += f". By itself today: {len(found.get('readied') or [])} handed back to the ghosts, {len(found.get('closed') or [])} closed."
    return text if len(text) <= MAX_WAITING_LINE else text[:MAX_WAITING_LINE - 1].rstrip() + "…"


def slowed_line(conn, tenant_id: str, now: datetime) -> str | None:
    """The merge-share guard's sentence from the newest good tick of the
    last two hours (`fleet.tick` `self_starts`), or None: a tick that no
    longer says it ends it."""
    row = conn.execute("SELECT payload->>'self_starts' FROM event WHERE tenant_id = %s AND type = 'fleet.tick' AND payload->'slots' IS NOT NULL "
                       "AND occurred_at >= %s AND occurred_at <= %s ORDER BY occurred_at DESC, recorded_at DESC, seq DESC LIMIT 1",
                       (tenant_id, now - timedelta(hours=2), now)).fetchone()
    return row[0] if row and row[0] else None


def _rows(conn, tenant_id: str, since: datetime, until: datetime | None = None) -> list:
    query = ("SELECT e.payload, e.occurred_at, e.session_id, s.short_id, w.title FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
             "JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id WHERE e.tenant_id = %s AND e.type = %s AND e.occurred_at >= %s")
    params: list = [tenant_id, TYPE, since]
    if until is not None:
        query += " AND e.occurred_at < %s"
        params.append(until)
    return conn.execute(query + " ORDER BY e.occurred_at, e.seq", params).fetchall()


def latest(conn, tenant_id: str, since: datetime) -> dict:
    """{card: {verdict, by, evidence, lane, line, title, at, session_id}}:
    each card's newest verdict since `since`."""
    out = {}
    for payload, at, session_id, short, title in _rows(conn, tenant_id, since):
        payload = payload or {}
        if isinstance(payload.get("card"), str):
            out[payload["card"]] = {**{k: payload.get(k) for k in ("verdict", "by", "evidence", "lane", "line", "title")}, "at": at,
                                    "session_id": session_id, "short_id": f"GS-{short}" if short else None,
                                    "session_title": title}
    return out


_DID = {"done": "settled", "agent": "handed on"}


def cleared(conn, tenant_id: str, since: datetime, until: datetime | None = None) -> list:
    """The cards the keeper took off the owner's list between `since` and
    `until` (settled as done, or handed on), newest first, each once:
    {card, title, verdict, by, evidence, lane, line, at, session_id}."""
    found = {}
    for payload, at, session_id, _short, title in _rows(conn, tenant_id, since, until):
        payload = payload or {}
        if payload.get("verdict") in _DID and isinstance(payload.get("card"), str):
            own = title if not TRACKER_CARD_RE.fullmatch(payload["card"]) else payload["card"]    # a tracker card's session is the keeper's own
            found[payload["card"]] = {"card": payload["card"], "title": payload.get("title") or own, "verdict": payload["verdict"],
                                      "decision": payload.get("decision"), "who": payload.get("who"),
                                      "by": payload.get("by"), "evidence": payload.get("evidence"), "lane": payload.get("lane"),
                                      "line": payload.get("line"), "at": at, "session_id": session_id}
    return sorted(found.values(), key=lambda c: c["at"], reverse=True)


def _title(item: dict) -> str:
    title = " ".join(str(item.get("title") or item.get("card") or "").split())
    return title[:47].rstrip() + "…" if len(title) > 48 else title


def _what(item: dict) -> str:
    title = _title(item)
    how = (f"done by {item['evidence']}" if item["verdict"] == "done" and item.get("evidence")
           else "done" if item["verdict"] == "done"
           else f"to the {item['lane']}" if item.get("lane") in ("coordinator", "lead") else "someone took it")
    return f"{title} ({how})"


def digest_line(items: list) -> str | None:
    """"VECTOR accepted 4, declined 1: a, b; 2 cards cleared for you: c (done
    by site#40), d (to the coordinator)" in at most MAX_DIGEST characters;
    None for none. Each one the owner can still override from its item."""
    if not items:
        return None
    decided = [item for item in items if item.get("decision") in ("accept", "decline")]
    rest = [item for item in items if item not in decided]
    parts = []
    if decided:
        who = next((item.get("who") for item in decided if item.get("who")), None) or "The lead"
        took = len([i for i in decided if i["decision"] == "accept"])
        parts.append(f"{who} accepted {took}, declined {len(decided) - took}: " + ", ".join(_title(i) for i in decided))
    if rest:
        parts.append(f"{len(rest)} card{'s' if len(rest) != 1 else ''} cleared for you: " + "; ".join(_what(item) for item in rest))
    text = "; ".join(parts)
    if len(text) > MAX_DIGEST:
        text = text[:MAX_DIGEST - 1].rstrip() + "…"
    return text


def _median(values: list):
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) // 2


def summary(conn, tenant_id: str, start: datetime, end: datetime, now: datetime) -> dict:
    """The keeper's statistics between `start` and `end`: the owner's cards
    opened (sessions that first came to Needs you or Proposed for him), the
    cards resolved by the keeper as already done, taken by someone else,
    found truly his, parked, and the median time a true owner card waits
    (from when it first asked him to when it stopped asking, or now)."""
    opened = conn.execute(
        "SELECT count(*) FROM (SELECT e.session_id, min(e.occurred_at) AS first FROM event e WHERE e.tenant_id = %s AND e.type = 'state.changed' "
        "AND e.payload->>'lane' IN ('needs_you', 'proposed') AND COALESCE(e.payload->>'owner_level', 'true') <> 'false' GROUP BY e.session_id) f "
        "WHERE f.first >= %s AND f.first < %s", (tenant_id, start, end)).fetchone()[0]
    counts = {verdict: set() for verdict in VERDICTS}
    by = {"lead": 0, "fact": 0, "settles": 0}
    owner_sessions = {}
    for payload, _at, session_id, _short, _title in _rows(conn, tenant_id, start, end):
        payload = payload or {}
        if payload.get("verdict") in counts and isinstance(payload.get("card"), str):
            counts[payload["verdict"]].add(payload["card"])
            if payload["verdict"] in _DID and payload.get("by") in by:
                by[payload["by"]] += 1
            if payload["verdict"] == "owner" and not TRACKER_CARD_RE.fullmatch(payload["card"]):
                owner_sessions[payload["card"]] = session_id
    waits = []
    for session_id in owner_sessions.values():
        rows = conn.execute("SELECT occurred_at, payload->>'lane' FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'state.changed' "
                            "ORDER BY seq", (tenant_id, session_id)).fetchall()
        first = next((at for at, lane in rows if lane in ("needs_you", "proposed")), None)
        if first is None:
            continue
        left = next((at for at, lane in rows if at > first and lane not in ("needs_you", "proposed")), None)
        waits.append(int(((left or now) - first).total_seconds()))
    return {"opened": opened, "resolved_done": len(counts["done"]), "taken": len(counts["agent"]), "owners": len(counts["owner"]),
            "parked": len(counts["not_yet"]), "cleared_by": by, "owner_wait_median_seconds": _median(waits), "owner_wait_cards": len(waits)}


def since_day(now: datetime) -> datetime:
    return now - timedelta(days=1)
