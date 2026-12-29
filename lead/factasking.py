"""Facts between companies, the lead's side (docs/lead-questions.md, decided
on 2026-12-22).

1. **The sheet.** After each new status feed the lead puts its own company's
   typed facts in the session store (`POST /v1/leads/facts`): the engine's
   commit, whether the fleet is on, how much it runs. They stay in this
   company's space until one of its owners lets another company ask. A store
   that has this off answers 404, and is asked again hours later.

2. **A question.** An owner's message to the lead, in no channel, that names a
   company of the settings' `lead_questions` and that no work came of: the
   lab's model picks which of the three facts it asks for, or none; the store
   gives them or says no; code writes the sentence. The sentence goes to that
   owner's screen alone. It is in no prompt and no log.

Nothing here starts, files or decides anything. Standard library only.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from scheduling import _brief_zone as zone_of

FACTS = ("engine", "fleet", "flow")
FLOW = ("started", "merged", "stuck", "blocked")
SPANS = (("today", "today"), ("week", "seven_days"))          # the sheet's word, the feed's
DRIVERS = ("heartbeat", "schedule", "event")
MOST = 9999
START_SECONDS = 60.0            # until the first sheet after a start
PASS_SECONDS = 300.0
OFF_SECONDS = 6 * 3600.0
ANSWER_SECONDS = 180.0          # the hard end of one question, the model's pick and the store's answer together
TELL_SECONDS = 30.0
SHEET_SECONDS = 60.0
LEFT_OPEN = 10                  # calls past their hard end whose sockets are still open; with more, nothing new is asked
TRIES = 3                       # one question, with one key
WAITING = 5                     # questions asked at once or waiting for it; one more gets the reply without
_COMPANY_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_TIME_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def parse(data) -> dict:
    """The setting `lead_questions`: {company's slug: its name}, {} when left out. ValueError otherwise."""
    if data is None:
        return {}
    if (not isinstance(data, dict) or not 1 <= len(data) <= 20 or not all(isinstance(k, str) and _COMPANY_RE.fullmatch(k) for k in data)
            or not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .&-]{0,23}", v) for v in data.values())):
        raise ValueError("`lead_questions` is {\"<company>\": \"<its name>\"}, or left out")
    return dict(data)


def _time(value) -> str | None:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        return None
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")          # a day there is: the store refuses a whole sheet for one that is not
    except ValueError:
        return None
    return value


def sheet(feed: dict) -> dict | None:
    """The fact sheet of a status feed, or None for a feed with no time.
    What the feed does not say, or says in another shape, is null: not known."""
    read_at = _time(feed.get("generated_at"))
    if read_at is None:
        return None
    engine = feed.get("engine") if isinstance(feed.get("engine"), dict) else {}
    counts = feed.get("counts") if isinstance(feed.get("counts"), dict) else {}

    def count(name: str, window: str) -> int | None:
        held = counts.get(window) if isinstance(counts.get(window), dict) else {}
        value = held.get(name)
        return min(value, MOST) if type(value) is int and value >= 0 else None
    commit = engine.get("commit")
    return {"schema": 1, "read_at": read_at, "facts": {
        "engine": {"commit": commit if isinstance(commit, str) and _COMMIT_RE.fullmatch(commit) else None, "taken_at": _time(engine.get("taken_at"))},
        "fleet": {"on": feed["enabled"] if type(feed.get("enabled")) is bool else None, "tick_at": read_at,
                  "driver": feed["driver"] if feed.get("driver") in DRIVERS else None},
        "flow": {name: {span: count(name, window) for span, window in SPANS} for name in FLOW}}}


def named(text: str, companies: dict) -> list:
    """The companies the words name, by slug or name, as whole words."""
    return [slug for slug, name in companies.items()
            if any(re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text, re.IGNORECASE) for word in {slug, name})]


def _when(value, zone) -> str:
    try:
        at = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(zone or timezone.utc)
    except (TypeError, ValueError):
        return "at a time not known"
    return f"{at.day} {at:%B %H:%M %Z}"


def _number(value) -> str:
    return "not known" if type(value) is not int else f"{value} or more" if value >= MOST else str(value)


def sentence(company: str, answer: dict, zone) -> str:
    """What the owner reads, from the values alone. The store checked their shapes and this holds them to it again."""
    facts, out = answer["facts"], []
    if "engine" in facts:
        commit = facts["engine"]["commit"]
        out.append(f"{company} runs the engine at `{commit[:8]}`, taken {_when(facts['engine']['taken_at'], zone)}." if isinstance(commit, str) and _COMMIT_RE.fullmatch(commit)
                   else f"Which engine {company} runs is not known.")
    if "fleet" in facts:
        on = facts["fleet"]["on"]
        out.append(f"{company}'s fleet is {'on' if on is True else 'off' if on is False else 'not known to be on or off'}; it last looked for work {_when(facts['fleet']['tick_at'], zone)}.")
    if "flow" in facts:
        def said(span):
            return ", ".join(f"{name} {_number(facts['flow'][name][span])}" for name in FLOW)
        out.append(f"{company}'s work today: {said('today')}. Over seven days: {said('week')}.")
    return " ".join(out) + f" (From {company}'s own fact sheet of {_when(answer.get('read_at'), zone)}.)"


def refusal(company: str, slug: str, facts: list, state: str, read_at, zone, us: str) -> str | None:
    """What the owner reads when the store gave nothing, or None when it is no answer about them."""
    if state == "not_open":
        return (f"I can't tell: {company} does not let us ask for that. One of its owners can, signed in, with "
                f"`bromigos ghosts facts allow {us} {' '.join(facts)}`.")
    if state == "stale":
        return f"I can't tell: {company}'s own facts are " + (f"from {_when(read_at, zone)}, too old to pass on." if read_at else "not there yet.")
    if state == "cap":
        return f"I can't ask {company} again today: I asked as often as I may in a day. Ask me again tomorrow."
    if state == "too_many":
        return "I can't ask another company again today: today's questions to all of them are used. Ask me again tomorrow."
    return None


class Late(Exception):
    """A call that had not ended by its hard end, or that found too many such still open."""


class Calls:
    """Calls with a hard end each: a socket's timeout is for each read, so an
    answer a byte at a time never meets one. One left behind ends with its
    socket; at most `most` of them are open, and `over` tells it to do no more."""

    def __init__(self, most: int):
        self.most, self.left, self._lock = most, 0, threading.Lock()

    def within(self, seconds: float, call):
        """What `call(over)` gives or raises, or Late."""
        with self._lock:
            if self.left >= self.most:
                raise Late
        over, held = threading.Event(), {}

        def run():
            try:
                held["answer"] = call(over)
            except Exception as error:  # noqa: BLE001  (raised below, on the thread that waits)
                held["error"] = error
            with self._lock:
                held["ended"] = True
                if over.is_set():
                    self.left -= 1
        thread = threading.Thread(target=run, name="factasking-call", daemon=True)
        thread.start()
        thread.join(seconds)
        with self._lock:
            if "ended" not in held:
                over.set()
                self.left += 1
                raise Late
        if "error" in held:
            raise held["error"]
        return held["answer"]


class FactAsking:
    def __init__(self, lead, helpers: dict, read_token, opener, companies: dict, clock=time.time, sleep=time.sleep):
        self.lead, self.h, self.read_token, self.opener, self.companies, self.clock, self.sleep = lead, helpers, read_token, opener, companies, clock, sleep
        self._kept = ""                 # the feed whose facts the store has
        self._said = ""                 # the last result logged
        self._lock, self._one = threading.Lock(), threading.Lock()
        self._waiting = 0
        # Each its own: hung questions never keep a reply from its owner, or the sheet from the store.
        self.calls, self.telling, self.sheets = Calls(LEFT_OPEN), Calls(LEFT_OPEN), Calls(3)

    def _store(self, path: str, body: dict) -> tuple:
        """(status, the store's answer or None)."""
        token, url = self.read_token(), self.lead.settings.sessions_url
        if not token or not url:
            return 0, None
        request = urllib.request.Request(f"{url}{path}", data=json.dumps(body, separators=(",", ":")).encode("ascii"), method="POST",
                                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "agent-lead"})
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(16 * 1024 + 1)
        except urllib.error.HTTPError as error:
            with error:
                status = error.code
                try:
                    raw = error.read(16 * 1024 + 1)
                except (http.client.HTTPException, OSError):
                    return status, None
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            return 0, None
        try:
            answer = json.loads(raw.decode("utf-8")) if len(raw) <= 16 * 1024 else None
        except (ValueError, UnicodeDecodeError):
            answer = None
        return status, answer if isinstance(answer, dict) else None

    # -- the sheet -----------------------------------------------------------
    def keep_once(self, over: threading.Event | None = None) -> str:
        """Put this company's newest facts in the store: `kept`, `same` (the feed is the one it has), `no_feed`, `off` or `refused_<status>`."""
        facts = sheet(self.lead.broker.feed() or {})
        if facts is None:
            return "no_feed"
        if facts["read_at"] == self._kept:
            return "same"
        if over is not None and over.is_set():
            return "late"
        status, _ = self._store("/v1/leads/facts", facts)
        if status == 200:
            self._kept = facts["read_at"]
            return "kept"
        return "off" if status == 404 else f"refused_{status}" if status else "unreachable"

    def run(self, stop: threading.Event) -> None:
        delay = START_SECONDS
        while not stop.wait(delay):
            try:
                result = self.sheets.within(SHEET_SECONDS, self.keep_once)
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                result = f"error_{type(error).__name__}"
            said = "kept" if result == "same" else result
            if said != self._said:
                self.lead.log.say(event="lead_facts", result=said)
                self._said = said
            delay = OFF_SECONDS if result == "off" else PASS_SECONDS

    # -- a question ----------------------------------------------------------
    def asks(self, text: str) -> bool:
        """Is this a message to ask for, and is there room for one more?"""
        with self._lock:
            return self._waiting < WAITING and len(named(text, self.companies)) == 1

    def later(self, direction_id: str, text: str, finish) -> None:
        """Ask on a thread of its own, so the desk goes on. `finish` gets the
        line, or None, and gives the store's status; tried again when that was not reached."""
        with self._lock:
            self._waiting += 1

        def ask():
            said = None
            try:
                with self._one:
                    said = self.calls.within(ANSWER_SECONDS, lambda over: self.answer(direction_id, text, over))
            except Exception as error:  # noqa: BLE001  (the owner has the reply without it)
                self.lead.log.say(event="lead_question", result=f"error_{type(error).__name__}", facts=[])
            try:
                for attempt in range(TRIES):
                    if attempt:
                        self.sleep(2.0 * attempt)
                    try:
                        status = self.telling.within(TELL_SECONDS, lambda _over: finish(said))
                    except Late:
                        status = 0
                    if status not in (0, 429, 500, 502, 503, 504):
                        return
                self.lead.log.say(event="lead_question", result="not_delivered", facts=[])
            finally:            # only now is there room for another: a slow store never gathers threads
                with self._lock:
                    self._waiting -= 1
        threading.Thread(target=ask, name="factasking-one", daemon=True).start()

    def answer(self, direction_id: str, text: str, over: threading.Event | None = None) -> str | None:
        """The line for an owner's question that the other company's facts
        answer, or None: it is no such question, or nothing came of it."""
        found = named(text, self.companies)
        if len(found) != 1:
            return None
        slug, name = found[0], self.companies[found[0]]
        facts = self._which(text)
        if not facts:
            return None
        zone = zone_of((self.lead.broker.feed() or {}).get("timezone"))         # before the question: nothing is waited for after its answer
        # One question for one message: read again, it is that one or, with other facts picked, a conflict and no second one.
        key = hashlib.sha256(f"lead-question:{direction_id}:{slug}".encode("ascii")).hexdigest()[:32]
        body = {"schema": 1, "key": key, "to": slug, "facts": facts, "origin": {"kind": "owner", "direction": direction_id}}
        for attempt in range(TRIES):
            if attempt:
                self.sleep(2.0 * attempt)
            if over is not None and over.is_set():          # the owner has the reply without it: no question after that
                return None
            status, answer = self._store("/v1/leads/questions", body)
            if status not in (0, 503):
                break
        code = ((answer or {}).get("error") or {}).get("code") if isinstance((answer or {}).get("error"), dict) else ""
        state = code if status == 429 and code in ("cap", "too_many") else str((answer or {}).get("state") or "")
        # What was asked and how it ended, never a value: this log is not the owners' alone.
        self.lead.log.say(event="lead_question", result=state if state in ("given", "not_open", "stale", "cap", "too_many") else f"refused_{status}", facts=facts)
        try:
            if status == 200 and state == "given":
                return sentence(name, answer, zone)
            return refusal(name, slug, facts, state, _time((answer or {}).get("read_at")), zone, self.lead.settings.business)
        except (KeyError, TypeError):
            return None

    def _which(self, text: str) -> list:
        """Which of the facts the words ask for: the lab's model picks from the list, and anything else is none."""
        user = self.h["block"]("QUESTION", self.h["redact"](text), secrets.token_hex(8)) + "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.chat(self.lead.settings.local_model, self.h["prompt"], user, max_tokens=100, caller="lead-facts")
        data = self.h["strict_object"](answer, {"facts"}) if answer is not None else None
        picked = data["facts"] if data is not None and isinstance(data["facts"], list) else []
        return [name for name in FACTS if name in picked] if all(isinstance(p, str) and p in FACTS for p in picked) else []
