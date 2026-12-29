from __future__ import annotations

import http.client
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from agentlib.coordination import parse

if TYPE_CHECKING:
    from lead import Job, Lead


# A founder's "restart GS-n" to VECTOR (docs/lead.md,
# "Restarting a stuck ticket from chat"): that session's stuck
# ticket starts again fresh, once, as an owner's "try again" on its card.
_RESTART = re.compile(r"(?:(?:please|can you|could you|go ahead and)\s+)?restart\s+(GS-[1-9][0-9]{0,15})[.!]?", re.I)
_TICKET = re.compile(r"([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)/([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})")


def restart(lead: Lead, job: Job) -> dict | None:
    """"restart GS-n" from a founder's verified private message: the session
    store says which ticket that session of this company works on (another
    company's session is never found there), and the lead leaves one request
    of kind `restart` with the broker. The tick checks the ticket like a
    person's start label and starts it once; nothing here starts anything.
    None when the text is not a restart."""
    from lead import _open, one_line, read_secret, utc

    found = _RESTART.fullmatch(job.text.strip())
    if found is None:
        return None
    session = "GS-" + found.group(1)[3:]
    if job.provenance != "owner_verified" or job.channel != "brodec-dm":
        return lead._finish(job, "kept", "Nothing restarted: a restart needs your verified private BRODEC message.")
    token = read_secret(lead.settings.sessions_token_file) if lead.settings.sessions_token_file else ""
    if not lead.settings.sessions_url or not token:
        return lead._finish(job, "kept", "Nothing restarted: the session store connection is not configured.")
    request = urllib.request.Request(lead.settings.sessions_url + "/v1/session/ticket", data=json.dumps({"ref": session}).encode(),
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
    try:
        with _open(request, timeout=4) as response:
            raw = response.read(4096 + 1)
            answer = json.loads(raw) if response.status == 200 and len(raw) <= 4096 else None
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            return lead._finish(job, "kept", f"Nothing restarted: {session} is not a ticket's session of this company.")
        return lead._finish(job, "kept", f"Nothing restarted: the session store refused to say which ticket {session} is (HTTP {error.code}).")
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        return lead._finish(job, "kept", f"Nothing restarted: the session store did not say which ticket {session} is.")
    ticket = answer.get("ticket") if isinstance(answer, dict) and answer.get("session") == session else None
    named = _TICKET.fullmatch(ticket) if isinstance(ticket, str) else None
    if named is None:
        return lead._finish(job, "kept", f"Nothing restarted: the session store did not say which ticket {session} is.")
    now = lead.clock()
    title = one_line(f"Restart {session} ({ticket})", 120)
    made = {
        "request_id": lead.new_id(), "business": lead.settings.business, "kind": "restart", "repo": named.group(2), "title": title,
        "body": f"A founder asked VECTOR to restart {session}, the session of {ticket}.", "paths": [], "size": 1,
        "source": {"intake_id": job.intake_id, "provenance": "lead_restart", "quote": one_line(job.text, 500)},
        "agreement": "agreed", "decided_at": utc(now), "target": "restart",
        "key": f"restart/{named.group(2)}#{named.group(3)}/{time.strftime('%Y%m%dT%H', time.gmtime(now))}", "decision": "restart",
        "session": session, "ticket": ticket,
    }
    taken = lead.broker.leave(made)
    if taken not in ("queued", "known"):
        return lead._finish(job, "kept", f"Nothing restarted: the broker did not take the restart of {session} ({taken}).")
    return lead._finish(job, "starting", f"Restarting {session} ({ticket}): if it is stuck, it starts again fresh within a tick, with the "
                        "same checks as a new start label.", request_id=made["request_id"])


def intake(lead: Lead, job: Job) -> dict | None:
    from lead import _open, read_secret

    restarted = restart(lead, job)
    if restarted is not None:
        return restarted
    if parse(job.text) is None:
        return None
    if job.provenance != "owner_verified" or job.channel != "brodec-dm":
        return lead._finish(job, "kept", "No coordination sent: this needs your verified private BRODEC message.")
    token = read_secret(lead.settings.sessions_token_file)
    if not lead.settings.sessions_url or not token:
        return lead._finish(job, "kept", "No coordination sent: the session store connection is not configured.")
    body = {"text": job.text, "ref": job.ref, "provenance": job.provenance, "channel": job.channel}
    request = urllib.request.Request(lead.settings.sessions_url + "/v1/coordinate", data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
    try:
        with _open(request, timeout=4) as response:
            raw = response.read(128 * 1024 + 1)
            if response.status != 200 or len(raw) > 128 * 1024:
                return lead._finish(job, "kept", "Coordination delivery is unconfirmed. Check the session messages before sending another nudge.")
            receipt = json.loads(raw)
    except urllib.error.HTTPError as error:
        error.close()
        return lead._finish(job, "kept", f"No coordination confirmed: the store refused it (HTTP {error.code}). Check the company, session and owner binding.")
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed. Check the session messages before sending another nudge.")
    if (not isinstance(receipt, dict) or receipt.get("schema") != 1 or not isinstance(receipt.get("receipts"), list)
            or not isinstance(receipt.get("command_id"), str) or not re.fullmatch(r"[0-9a-f]{64}", receipt["command_id"])):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned no receipt.")
    rows = receipt["receipts"]
    states = ("queued", "delivered", "read", "answered", "acknowledged", "held", "refused", "expired", "stale_pane", "declined", "withdrawn")
    if (len(rows) > 25 or any(not isinstance(row, dict) or type(row.get("http_status")) is not int
                             or not 200 <= row["http_status"] <= 599
                             or (row["http_status"] == 200 and row.get("state") not in states) for row in rows)):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned an invalid receipt.")
    queued = [r for r in rows if r.get("http_status") == 200 and r.get("state") in ("queued", "delivered", "read", "answered", "acknowledged")]
    if any(not isinstance(r.get("message_id"), str) or not r["message_id"] or not isinstance(r.get("delivery"), dict)
           or r["delivery"].get("when") not in ("now", "next_run", "ended") for r in queued):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned an invalid delivery receipt.")
    counts = receipt.get("counts")
    if (not isinstance(counts, dict) or set(counts) != {"active", "next_run", "ended", "refused", "inactive", "pending"}
            or any(type(n) is not int or n < 0 for n in counts.values()) or type(receipt.get("recipients")) is not int
            or sum(counts.values()) != receipt["recipients"]):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned invalid counts.")
    line = (f"Coordination {receipt['command_id'][:12]} recorded: {counts['active']} active recipients (read unconfirmed), "
            f"{counts['next_run']} queued for their next run, {counts['pending']} awaiting delivery, {counts['ended']} ended, "
            f"{counts['refused']} held or refused, {counts['inactive']} no longer deliverable. No new run started.")
    if receipt["recipients"] == 0:
        line = f"Coordination {receipt['command_id'][:12]}: no matching open ghost sessions; no messages sent."
    return lead._finish(job, "coordinated", line, coordination=receipt)


# ------------------------------------------------------------ stop and pause
# ticket 71 exercises recognition and filing with a fake dispatcher pending ticket 70.
STOP_KEYS = {"order", "session", "quote"}
STOP_MAX_QUOTE = 300
SESSION_RE = re.compile(r"GS-[1-9][0-9]{0,8}")
_STOP = r"stop|halt|cancel|kill|end"
_PAUSE = r"pause|hold"
STOP_WORDS = {order: re.compile(rf"\b(?:{words})\b", re.I) for order, words in (("stop", _STOP), ("pause", _PAUSE))}
_CONTEXT_COMMAND = re.compile(rf"(?:please\s+|(?:can|could) you\s+)?(?:{_STOP}|{_PAUSE})\s+(?:it|that)(?:\s+please)?[.!?]?", re.I)
_NAMED = re.compile(r"(?<![\w-])(?ai:GS)-[1-9][0-9]{0,8}(?!\w|-\w)")
# A malformed reference must not let "that" borrow a different ghost from chat context.
_GHOSTISH = re.compile(r"(?ai:GS)-[0-9]|(?<![^\W_])(?ai:GS)[\s_-]*[0-9]")
_REDACTION = re.compile(r"\[REDACTED(?:_[A-Z_]+)?\]")
CONTEXT_SECONDS = 600
CONTEXT_KEPT = 50


@dataclass(frozen=True)
class StopRequest:
    request_id: str
    order: str
    session: str
    text: str
    quotes: tuple[str, str]


def owner_dm(job: Job) -> bool:
    from lead import _MATRIX_EVENT_RE
    from ledger import private_turn

    return job.channel == "brodec-dm" and private_turn(job, "owner_verified", _MATRIX_EVENT_RE)


class ChatContext:
    """The founder's own recent verified private messages, in the order the
    lead took them (`Lead.intake`), so a "stop that" can be tied to the one
    ghost the message before it named. In memory only: after a restart
    nothing is context, and a "stop that" stops nothing."""

    def __init__(self):
        self._lock = threading.Lock()
        self._kept: list = []

    def note(self, job: Job, now: float) -> None:
        from lead import _MATRIX_ROOM_RE

        if not owner_dm(job) or not _MATRIX_ROOM_RE.fullmatch(job.room):
            return
        with self._lock:
            self._kept = [entry for entry in self._kept if now - entry["at"] <= CONTEXT_SECONDS]
            if any(entry["ref"] == job.ref for entry in self._kept):
                return
            self._kept = self._kept[-(CONTEXT_KEPT - 1):]
            self._kept.append({"at": now, "ref": job.ref, "room": job.room, "text": job.text})

    def preceding(self, job: Job, now: float) -> str | None:
        """Contextual resolution, first half: the founder's own words in the
        message just before this one in the same room, within the window,
        while both are still kept. It reads no ghost's number."""
        from channelasks import own_words

        with self._lock:
            kept = list(self._kept)
        mine = next((n for n, entry in enumerate(kept) if entry["ref"] == job.ref and entry["room"] == job.room), None)
        if mine is None:
            return None
        entry = next((entry for entry in reversed(kept[:mine]) if entry["room"] == job.room), None)
        if entry is None or now - entry["at"] > CONTEXT_SECONDS:
            return None
        return own_words(entry["text"])

    def before(self, job: Job, now: float) -> tuple[str, str] | None:
        """The immediately preceding message in this room and the one ghost it names."""
        words = self.preceding(job, now)
        session = context_ghost(words) if words is not None else None
        return (words, session) if session is not None else None


def sessions_named(words: str) -> list:
    return list(dict.fromkeys(m.group(0).upper() for m in _NAMED.finditer(words)))


def explicit_ghosts(words: str) -> list | None:
    """Explicit-ID recognition: the ghosts the words name as whole references,
    in order and once each, or None when they hold a malformed one. It reads
    no chat context."""
    return None if malformed(words) else sessions_named(words)


def context_ghost(words: str) -> str | None:
    """Contextual resolution, second half: the one ghost an earlier message's
    words name, by explicit-ID recognition alone. None when they name none,
    several, or something malformed: "that" never borrows a number from them."""
    named = explicit_ghosts(words)
    return named[0] if named is not None and len(named) == 1 else None


def malformed(words: str) -> bool:
    """Whether the words hold something shaped like a ghost's number that is
    not one as a whole token: "GS-41backup", "GS-41-b", "XGS-41", "GS 41",
    "GS41", "GS-0". Such words name no ghost, and "that" never stands in for one."""
    whole = {m.start() for m in _NAMED.finditer(words)}
    return any(m.start() not in whole for m in _GHOSTISH.finditer(words))


def parse_stop_reading(data: dict | None) -> dict | None:
    """One reading, checked: {order, session, quote}, or None when it is not
    in the shape asked for. `order` "none" is a reading that says no order.
    A quote longer than asked is no reading: cut to fit, a true beginning
    would pass for words the founder never wrote after it."""
    if not isinstance(data, dict) or set(data) != STOP_KEYS or data["order"] not in ("stop", "pause", "none"):
        return None
    if data["order"] == "none":
        return {"order": "none", "session": None, "quote": ""}
    session, quote = data["session"], data["quote"]
    if (not isinstance(session, str) or not SESSION_RE.fullmatch(session.upper()) or not isinstance(quote, str) or not quote.strip()
            or len(quote) > STOP_MAX_QUOTE):
        return None
    return {"order": data["order"], "session": session.upper(), "quote": quote}


def matches_stop(reading: dict, order: str, session: str, words: str) -> bool:
    quote = reading["quote"]
    return ((reading["order"], reading["session"]) == (order, session) and STOP_WORDS[order].search(quote) is not None
            and any(quote in part for part in _REDACTION.split(words)))


def read_stop(lead: Lead, words: str, intake_id: str, earlier: str | None = None) -> tuple:
    """(local reading, frontier reading, whether the frontier's is a second
    reading of another family): each None when not had. `earlier`: the
    founder's message before this one, which may say which ghost "that" is."""
    from lead import _block, strict_object

    tag = secrets.token_hex(8)
    user = (_block("EARLIER MESSAGE", earlier, tag) if earlier is not None else "") + _block("OWNER MESSAGE", words, tag)
    user += "\nNow answer with the one JSON object.\n"
    found: dict = {}

    def local():
        answer = lead.gateway.chat(lead.settings.local_model, lead.stop_prompt, user, max_tokens=300)
        found["local"] = (parse_stop_reading(strict_object(answer, STOP_KEYS)) if answer is not None else None, lead.gateway.chat_answered())

    thread = threading.Thread(target=local, daemon=True)
    thread.start()
    answer = lead.gateway.respond(lead.stop_prompt, user, intake_id=intake_id, purpose="reading", others=True)
    frontier = parse_stop_reading(strict_object(answer, STOP_KEYS)) if answer is not None else None
    thread.join(lead.settings.model_seconds + 5)
    local_reading, local_model = found.get("local", (None, ""))
    # A configured route cannot establish who read a stop or pause request.
    independent = frontier is not None and bool(local_model) and lead.gateway.second_reading(local_model)
    return local_reading, frontier, independent


def stop_order(lead: Lead, job: Job, dispatch: Callable[[StopRequest], None]) -> dict | None:
    """Read a possible order in verified private chat and file it through the injected dispatcher."""
    from channelasks import own_words

    if not owner_dm(job):
        return None
    words = own_words(job.text)
    actions = [order for order, pattern in STOP_WORDS.items() if pattern.search(words)]
    if not actions:
        return None
    named = explicit_ghosts(words)
    if named is None:
        lead.log.say(event="stop_order", result="malformed", intake_id=job.intake_id)
        return lead._finish(job, "kept", "Nothing was stopped or paused: I could not read a ghost's number in that as a whole word. "
                                         "Say it as \"stop GS-12\" or \"pause GS-12\", or press Stop or Pause on its card.")
    sessions, earlier = named, None
    if not sessions:
        if not _CONTEXT_COMMAND.fullmatch(words.strip()):
            return None
        context = lead.chat_context.before(job, lead.clock())
        if context is None:
            return None
        earlier, session = context
        sessions = [session]
    if len(actions) != 1 or len(sessions) != 1:
        return lead._finish(job, "kept", "Nothing was stopped or paused. Say which one ghost to stop or pause.")
    order, session = actions[0], sessions[0]
    local, frontier, second = read_stop(lead, words, job.intake_id, earlier)
    if local is not None and frontier is not None and local["order"] == frontier["order"] == "none":
        return None
    if not second:
        lead.log.say(event="stop_order", result="one_reading", intake_id=job.intake_id)
        return lead._finish(job, "kept", f"Nothing was stopped or paused: I could not read that twice, and a stop from chat needs two readings "
                                         f"that agree. To stop or pause {session}, press Stop or Pause on its card.")
    if local is None or frontier is None or not all(matches_stop(reading, order, session, words) for reading in (local, frontier)):
        lead.log.say(event="stop_order", result="disagree", intake_id=job.intake_id)
        return lead._finish(job, "kept", f"Nothing was stopped or paused: my two readings of your message did not agree on what to do and to "
                                         f"which ghost, or I could not tie them to your exact words. Say it as \"stop GS-12\" or \"pause GS-12\", "
                                         f"or press Stop or Pause on its card.")
    claimed = lead.claim_stop(job.ref)
    if claimed == "duplicate":
        return lead._finish(job, "kept", "I already have that message. Nothing more was filed for it.")
    if claimed == "unavailable":
        return lead._finish(job, "kept", "I could not record the request ID. Nothing was filed.")
    try:
        dispatch(StopRequest(job.ref, order, session, words, (frontier["quote"], local["quote"])))
    except OSError as error:
        lead.log.say(event="stop_order", result="unconfirmed", intake_id=job.intake_id, reason=type(error).__name__)
        return lead._finish(job, "kept", f"I could not confirm the {order} request for {session}.")
    return lead._finish(job, "coordinated", f"Filed a {order} request for {session}.")
