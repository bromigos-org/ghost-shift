"""The purpose line's words (docs/sessions.md, "Purpose"; docs/lead.md).

The session store keeps, for each piece of work, a goal and a state of at
most six words each and a stage that the facts cap (no pull request, never
past 75; not merged, never 100). It writes the facts' own plain words on
every change. When a session's state changes, this pass asks the local model
once for better words (`prompts/purpose.md`, adapted from Cloudroom's thread
purpose prompt, Apache-2.0) and hands them back. The store takes them only for
the state they were made for and caps the stage again: nothing a model says
can raise it past the facts.

The facts, titles and quotes are other people's text: they go to the model
between markers, as data. The answer must be exactly one JSON object.
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

import passtime  # beside this file, here and in the image

POLL_SECONDS = 60.0
PER_PASS = 5                     # sessions worded per pass: one local model call each
MAX_TRIES = 2                    # a state whose words failed twice is left with the facts' own
# Pacing (2026-12-17): a busy session changes state every few minutes, and it
# was worded again each time: 375 asks of the lab's model in under five hours
# for 85 sessions, one of them 14 times, while the model's answers slowed down.
# Now a session is worded at most once in SESSION_GAP, and one whose words
# failed twice in a row rests for FAILED_REST: the facts' own words stand.
SESSION_GAP = 30 * 60.0
FAILED_REST = 6 * 3600.0
STAGES = (10, 25, 50, 75, 90, 100)
MAX_WORDS, MAX_CHARS = 6, 40
KEYS = {"goal", "state", "stage"}
_SES_RE = re.compile(r"ses_[0-9a-hjkmnp-tv-z]{26}")
# What the store refuses in a goal or a state: ids, paths, code.
_ID_LIKE = re.compile(r"`|[<>{}\\]|\b(?:ses|req|evt|wrk|att|cho|tnt)_[0-9a-z]{6,}|\bGS-[0-9]+\b|\bQ-[0-9]+\b|\b[A-Z]{2,10}-[0-9]+\b|#[0-9]+|"
                      r"\b[a-z0-9]+_[a-z0-9_]+\b|\b[\w.-]+/[\w./-]+|\b[\w-]+\.(?:py|rs|ts|js|md|yml|yaml|json|sql|sh|toml)\b")
FIELDS = ("title", "goal_quote", "plain", "lane", "stage", "cap", "facts", "previous")


def words_ok(text) -> str | None:
    """A goal or a state as the store takes it, or None."""
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if not text or len(text) > MAX_CHARS or len(text.split(" ")) > MAX_WORDS or _ID_LIKE.search(text):
        return None
    return text


def parse_words(answer, strict_object, cap: int) -> dict | None:
    """The model's answer: exactly {goal, state, stage}, each within its
    bounds, the stage one of the six and not above the cap. None otherwise."""
    data = strict_object(answer, KEYS)
    if data is None:
        return None
    goal, state, stage = words_ok(data["goal"]), words_ok(data["state"]), data["stage"]
    if goal is None or state is None or isinstance(stage, bool) or stage not in STAGES:
        return None
    return {"goal": goal, "state": state, "stage": min(stage, cap if cap in STAGES else 75)}


class Purpose:
    """The lead's pass over the sessions whose words are due."""

    def __init__(self, lead, helpers: dict, opener, read_token, clock=time.time):
        self.lead, self.h, self.opener, self.read_token, self.clock = lead, helpers, opener, read_token, clock
        # The file's first lines are its licence note, for people: not sent to the model.
        self.prompt = re.sub(r"\A<!--.*?-->\s*", "", helpers["load_prompt"]("purpose.md"), flags=re.S)
        self._tries: dict = {}
        self._asked: dict = {}           # session -> when it was last worded
        self._failed: dict = {}          # session -> no answers in a row

    @property
    def enabled(self) -> bool:
        settings = self.lead.settings
        return bool(settings.sessions_url) and getattr(settings, "purpose_lines", True)

    def _store(self, method: str, path: str, body: dict | None = None, errors: bool = False) -> tuple:
        """(status, the answer's JSON object or None). An error answer's body is read only when `errors` is
        set (the building pass, for the store's refusal code); otherwise it is None, as always."""
        token = self.read_token()
        if not token:
            return 0, None
        data = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii") if body is not None else None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.lead.settings.sessions_url}{path}", data=data, method=method, headers=headers)
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(256 * 1024 + 1)
        except urllib.error.HTTPError as error:
            with error:
                if not errors:
                    return error.code, None
                status = error.code
                try:
                    raw = error.read(256 * 1024 + 1)
                except (OSError, ValueError, http.client.HTTPException):
                    return status, None         # a body that breaks off (IncompleteRead): the status still stands
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, None
        return status, answer if isinstance(answer, dict) else None

    def due(self) -> list:
        status, page = self._store("GET", f"/v1/purpose/due?limit={PER_PASS * 2}")
        items = (page or {}).get("sessions") if status == 200 else None
        out = []
        for item in items if isinstance(items, list) else []:
            if (isinstance(item, dict) and isinstance(item.get("session_id"), str) and _SES_RE.fullmatch(item["session_id"])
                    and isinstance(item.get("source_seq"), int) and not isinstance(item.get("source_seq"), bool)
                    and self._tries.get((item["session_id"], item["source_seq"]), 0) < MAX_TRIES and self.may_ask(item["session_id"])):
                out.append(item)
        return out[:PER_PASS]

    def may_ask(self, session: str) -> bool:
        """Not worded in the last SESSION_GAP, and not resting after two failures in a row."""
        now, last = self.clock(), self._asked.get(session)
        rest = FAILED_REST if self._failed.get(session, 0) >= MAX_TRIES else SESSION_GAP
        return last is None or now - last >= rest

    def word(self, item: dict) -> str:
        """One session: the model's words, handed to the store. What became
        of it: `taken`, `stale`, `refused`, `no_answer`."""
        key = (item["session_id"], item["source_seq"])
        self._tries[key] = self._tries.get(key, 0) + 1
        self._asked[item["session_id"]] = self.clock()
        tag = secrets.token_hex(8)
        data = json.dumps({k: item.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("WORK", self.h["redact"](data), tag) + "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user, caller="lead-purpose", seconds=passtime.lab_seconds(self.lead.settings))
        words = parse_words(answer, self.h["strict_object"], item.get("cap") or 75) if answer is not None else None
        if words is None:
            self._failed[item["session_id"]] = self._failed.get(item["session_id"], 0) + 1
            return "no_answer"
        self._failed.pop(item["session_id"], None)
        status, _body = self._store("POST", "/v1/purpose", {"session_id": item["session_id"], "source_seq": item["source_seq"], **words})
        return {200: "taken", 409: "stale"}.get(status, "refused")

    def pass_once(self) -> int:
        done = 0
        for item in self.due():
            result = self.word(item)
            done += result == "taken"
            self.lead.log.say(event="purpose", result=result, session=item["session_id"])
        if len(self._tries) > 5000:
            self._tries.clear()
        if len(self._asked) > 5000:
            cutoff = self.clock() - FAILED_REST
            self._asked = {s: at for s, at in self._asked.items() if at >= cutoff}
            self._failed = {s: n for s, n in self._failed.items() if s in self._asked}
        return done

    def _paused(self, stop: threading.Event, delay: float) -> bool:
        """Wait for the next pass: woken by the store's changes
        (storewake.py), else the clock. True when stopping."""
        wake = getattr(self.lead, "wake", None)
        return wake.wait("purpose", stop, delay) if wake is not None else stop.wait(delay)

    def run(self, stop: threading.Event) -> None:
        delay = 20.0
        while not self._paused(stop, delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="purpose", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
