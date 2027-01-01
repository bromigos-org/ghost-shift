"""How many messages ghosts' work sent each other, how many were answered and
how long that took (ticket 7873; docs/sessions.md, "Ghost-to-ghost messages").

Counted before anyone changes how messages are delivered. Two sources, each
read as it is kept, and never a word of any message:

  - The session store's events (`message.sent`, `message.state`), as its
    events route reads them: {event_id, session_id, tenant_seq, type,
    occurred_at, actor, source {key}, payload}. Every message there, sent
    straight with the ghosts tool's `send` or put into a mailbox by the
    tick, with its replies (`reply_to`) and its states.
  - The tick's `Messages` ledger (agentlib/ghostmessages.py `lines`): what
    became of each message a run wrote in `messages.json`.

A transport receipt is not a reply. `delivered` and `read` say a note
reached a run and its model took a step after it; only these answer it:

  - a linked reply: a `message.sent` whose `reply_to` names the message;
  - an `answered` state: the ghost's words through the `reply` route (on the
    message only, never in an event), or the store settling a question.

A steer's `acknowledged` state (the ghost said what the steer changes) is
counted on its own, never as an answer. A reply is a message too: its kind,
its hand-off, its expiry and its own answers count like any other's.

Retries are counted once: the same event (`event_id`, or its type and
source key) read twice, a message read on both sides (the receiver's copy
and the sender's own, `out`, are one message by its id), a ledger key
written twice. A message read only on the sender's side counts, and coverage
says the receiver's side is missing. A message event that cannot be read
(no payload, no message id, no time it happened) counts under coverage. Events are put in order by when they happened,
not by when they were read, so a state or a reply read before its message
counts the same. Standard library only.
"""

from __future__ import annotations

import json
import re
import statistics
from datetime import datetime, timedelta, timezone

from . import ghostmessages, markers

__all__ = ["RECEIPTS", "ANSWERS", "ACKNOWLEDGED", "NOT_DELIVERED", "LEDGER_CHANNEL", "report", "text"]

RECEIPTS = ("delivered", "read")
ANSWERS = ("answered",)
ACKNOWLEDGED = "acknowledged"  # a steer acknowledged: not an answer
NOT_DELIVERED = ("expired", "refused", "declined", "stale_pane", "withdrawn")
LEDGER_CHANNEL = "messages.json (tick)"
_LEDGER_MARK = re.compile(r"\A<!-- agent-ghost-message key=(msg/[0-9]{1,15}/[1-9]) ")


def _time(value) -> datetime | None:
    try:
        return markers.parse_time(value) if value else None
    except (TypeError, ValueError):
        return None


def channel(payload: dict, actor: dict | None) -> str:
    """Who wrote to what kind of work: the sender's kind (a ghost, a person,
    VECTOR), the kind of its session, and the kind of the work it went to."""
    sender = str((payload.get("from_actor") or actor or {}).get("kind") or "unknown")
    ends = f"{payload.get('from_kind') or '-'} -> {payload.get('to_kind') or '-'}"
    return f"{sender}: {ends}"


def _minutes(delta: timedelta) -> float:
    return round(delta.total_seconds() / 60, 1)


def _spread(values: list) -> dict:
    if not values:
        return {"n": 0, "median_min": None, "p90_min": None, "max_min": None}
    ordered = sorted(values)
    p90 = ordered[min(len(ordered) - 1, max(0, -(-9 * len(ordered) // 10) - 1))]
    return {"n": len(ordered), "median_min": round(statistics.median(ordered), 1), "p90_min": p90, "max_min": ordered[-1]}


def _events(raw: list) -> tuple[list, int, int]:
    """The message events, each once, in the order they happened: (events,
    retries read, message events that could not be read)."""
    seen, out, retries, malformed = set(), [], 0, 0
    for event in raw:
        if not isinstance(event, dict) or event.get("type") not in ("message.sent", "message.state"):
            continue
        payload = event.get("payload")
        at = _time(event.get("occurred_at"))
        if not isinstance(payload, dict) or not payload.get("message_id") or at is None:
            malformed += 1
            continue
        ident = event.get("event_id") or (event["type"], (event.get("source") or {}).get("key"), payload.get("message_id"), payload.get("state"))
        if ident in seen:
            retries += 1
            continue
        seen.add(ident)
        out.append((at, int(event.get("tenant_seq") or 0), event))
    out.sort(key=lambda item: (item[0], item[1]))
    return [(at, event) for at, _seq, event in out], retries, malformed


def _store(raw: list, since: datetime, until: datetime) -> tuple[dict, dict]:
    events, retries, malformed = _events(raw)
    messages: dict = {}
    states: dict = {}
    for at, event in events:
        payload = event["payload"]
        mid = payload["message_id"]
        if event["type"] == "message.sent":
            copy = bool(payload.get("out"))
            if mid in messages:
                kept = messages[mid]
                if kept["out"] and not copy:
                    messages[mid] = {"at": at, "payload": payload, "actor": event.get("actor"), "out": False}  # the receiver's side wins
                elif kept["out"] == copy:
                    retries += 1  # the same message under another key (a relay's retry)
                continue  # otherwise the other side's copy of a message already read
            messages[mid] = {"at": at, "payload": payload, "actor": event.get("actor"), "out": copy}
        else:
            states.setdefault(mid, []).append((at, str(payload.get("state") or "")))
    channels: dict = {}
    gaps = {"retried_events": retries, "malformed_events": malformed,
            "sender_copy_only": sum(1 for m in messages.values() if m["out"] and since <= m["at"] < until), "states_without_message": 0, "replies_to_unknown": 0, "before_window": 0, "no_ends": 0}
    gaps["states_without_message"] = sum(1 for mid in states if mid not in messages)
    replies: dict = {}
    for mid, message in messages.items():
        parent = message["payload"].get("reply_to")
        if not parent:
            continue
        if parent not in messages:
            gaps["replies_to_unknown"] += 1
            continue
        # As the store marks it answered (sessions/sessions.py, send_message): a reply from the session the message
        # went to, or VECTOR's; the asker's own follow-up in the same thread answers nothing.
        sender = message["payload"].get("from_session")
        if (message["payload"].get("from_actor") or message["actor"] or {}).get("kind") == "vector" or (
                sender and sender == messages[parent]["payload"].get("to_session")):
            replies.setdefault(parent, []).append(message["at"])
    for mid, message in messages.items():
        payload, at = message["payload"], message["at"]
        if at < since:
            gaps["before_window"] += 1
            continue
        if at >= until:
            continue
        if not payload.get("to_kind") or (payload.get("from_session") and not payload.get("from_kind")):
            gaps["no_ends"] += 1
        name = channel(payload, message["actor"])
        row = channels.setdefault(name, {"messages": 0, "asks": 0, "notes": 0, "steers": 0, "replies": 0, "handoffs": 0,
                                         "expired": 0, "not_delivered": 0, "held": 0, "receipt_only": 0, "acknowledged": 0, "answered": 0,
                                         "answered_linked": 0, "answered_state_only": 0, "unanswered_open": 0,
                                         "_answer": [], "_delivery": []})
        row["messages"] += 1
        if payload.get("reply_to"):
            row["replies"] += 1  # and counted below like any message: a follow-up question is an ask that may be answered
        kind = payload.get("kind")
        row[{"ask": "asks", "steer": "steers"}.get(kind, "notes")] += 1
        if payload.get("asked_short") or payload.get("holder") in ("lead", "coordinator"):
            row["handoffs"] += 1  # a question the store gave to a part of the work or to the lead
        trail = [(t, s) for t, s in states.get(mid, []) if t < until]
        first_state = str(payload.get("state") or "queued")
        named = {s for _t, s in trail} | {first_state}
        linked = [t for t in replies.get(mid, []) if t < until]
        answered_at = [t for t, s in trail if s in ANSWERS] + linked
        delivered_at = [t for t, s in trail if s in RECEIPTS]
        if delivered_at:
            row["_delivery"].append(_minutes(min(delivered_at) - at))
        if answered_at:
            row["answered"] += 1
            row["answered_linked" if linked else "answered_state_only"] += 1
            row["_answer"].append(_minutes(max(min(answered_at) - at, timedelta(0))))
        elif ACKNOWLEDGED in named:
            row["acknowledged"] += 1  # a steer acknowledged: neither an answer nor its latency
        elif "expired" in named:
            row["expired"] += 1
        elif named & set(NOT_DELIVERED):
            row["not_delivered"] += 1
        elif "held" in named and not delivered_at:
            row["held"] += 1
        elif delivered_at:
            row["receipt_only"] += 1
        else:
            row["unanswered_open"] += 1
    for row in channels.values():
        row["answer_latency"] = _spread(row.pop("_answer"))
        row["delivery_latency"] = _spread(row.pop("_delivery"))
    return channels, gaps


def _ledger(comments: list, author: str, since: datetime, until: datetime) -> tuple[dict, dict]:
    lines = [line for line in ghostmessages.lines(comments, author) if since <= line["at"] < until]
    keys = {line["key"] for line in lines}
    written = 0
    for entry in comments:
        match = _LEDGER_MARK.match(str(entry.get("body") or ""))
        if match and match.group(1) in keys and (entry.get("user") or {}).get("login") == author:
            written += 1
    row = {"messages": len(lines), "questions": 0, "handoffs": 0, "fyis": 0, "sent": 0, "never": 0, "rules": {}}
    for line in lines:
        kind = line["block"].get("kind")
        row[{"question": "questions", "handoff": "handoffs"}.get(kind, "fyis")] += 1
        row["sent" if line["outcome"] == "send" else "never"] += 1
        row["rules"][line["rule"]] = row["rules"].get(line["rule"], 0) + 1
    # Every line of a key after its first is the same decision written again (the tick's retry); an edited line is not read.
    gaps = {"retried_lines": max(written - len(lines), 0), "replies_not_linkable": row["sent"]}
    return row, gaps


def report(events: list | None, ledger: list | None, author: str, until: datetime, days: int = 7) -> dict:
    """The report: {window, channels, ledger, coverage}. `events` or
    `ledger` None: that source was not given, and coverage says so."""
    until = until.astimezone(timezone.utc)
    since = until - timedelta(days=days)
    out: dict = {"window": {"since": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "until": until.strftime("%Y-%m-%dT%H:%M:%SZ"), "days": days},
                 "channels": {}, "ledger": None, "coverage": []}
    if events is None:
        out["coverage"].append("no session-store events given: direct sends, replies, receipts and expiry are not counted")
    else:
        out["channels"], gaps = _store(events, since, until)
        words = {"retried_events": "event(s) read twice, counted once",
                 "malformed_events": "message event(s) that cannot be read (no payload, message id or time it happened), not counted",
                 "sender_copy_only": "message(s) read only from the sender's own copy: the receiver's side is not in the input",
                 "states_without_message": "message(s) with a state but no message.sent in the input (sent before it, or not exported)",
                 "replies_to_unknown": "reply(ies) to a message not in the input",
                 "before_window": "message(s) sent before the window, left out",
                 "no_ends": "message(s) without both ends' kinds (written before the store named them)"}
        out["coverage"].extend(f"{n} {words[k]}" for k, n in gaps.items() if n)
    if ledger is None:
        out["coverage"].append("no Messages ledger given: messages written in messages.json are not counted")
    else:
        out["ledger"], gaps = _ledger(ledger, author, since, until)
        if gaps["retried_lines"]:
            out["coverage"].append(f"{gaps['retried_lines']} Messages ledger line(s) written again for a key already decided, counted once")
        if gaps["replies_not_linkable"]:
            out["coverage"].append(f"{gaps['replies_not_linkable']} messages.json message(s) sent: the ledger has no store message id, "
                                   "so their replies are counted only in the store's channels")
    return out


def text(made: dict) -> str:
    """The report for people: one block per channel, no message words."""
    window = made["window"]
    rows = [f"Messages between sessions, {window['since']} to {window['until']} ({window['days']} days)", ""]
    for name in sorted(made["channels"]):
        row = made["channels"][name]
        lat, dlv = row["answer_latency"], row["delivery_latency"]
        rows += [f"{name}",
                 f"  messages {row['messages']}: asks {row['asks']}, notes {row['notes']}, steers {row['steers']}, replies {row['replies']}; "
                 f"handed to a part or the lead {row['handoffs']}",
                 f"  answered {row['answered']} (linked reply {row['answered_linked']}, answered state only {row['answered_state_only']}); "
                 f"receipt only (delivered or read, no reply) {row['receipt_only']}; steer acknowledged (not an answer) {row['acknowledged']}; still waiting {row['unanswered_open']}; held {row['held']}; "
                 f"expired {row['expired']}; refused or dropped {row['not_delivered']}",
                 f"  time to answer (minutes): median {lat['median_min']}, p90 {lat['p90_min']}, max {lat['max_min']} (n={lat['n']}); "
                 f"time to delivery: median {dlv['median_min']} (n={dlv['n']})"]
    if not made["channels"]:
        rows.append("(no session-store messages in the window)")
    ledger = made["ledger"]
    if ledger is not None:
        rules = ", ".join(f"{k} {v}" for k, v in sorted(ledger["rules"].items())) or "none"
        rows += [LEDGER_CHANNEL,
                 f"  messages {ledger['messages']}: questions {ledger['questions']}, handoffs {ledger['handoffs']}, fyi {ledger['fyis']}; "
                 f"sent {ledger['sent']}, never {ledger['never']} ({rules})"]
    rows += ["", "Missing coverage:"] + [f"  - {line}" for line in made["coverage"] or ["none"]]
    return "\n".join(rows) + "\n"


def dumps(made: dict) -> str:
    return json.dumps(made, indent=2, sort_keys=True) + "\n"
