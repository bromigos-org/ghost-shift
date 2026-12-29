"""The lead answers a ghost's question to work no ghost is on (docs/lead.md,
"A question no ghost can answer"; the store's side is sessions/asks.py).

A ghost asks another ghost's work with `send`. The store gives the question
to the ghost on that work, or on the part of it that fits. When there is
none, it is the lead's. This thread reads those every POLL_SECONDS
(`GET /v1/asks`), each with the asker's ticket, the work it asked, and that
work's parts with their state and pull requests, and for each, once:

  1. a question whose honest answer would widen the ticket, or that is a
     founder's, is passed on (`cannot`), no model asked;
  2. the frontier model answers in words from those blocks only, naming
     which it relied on (prompt `ask.md`);
  3. this code checks it: an answer that names no block it was shown, is
     too long, or would widen the ticket is never sent;
  4. the store gives the words to the ghost that asked and posts them in the
     thread. `cannot`, or TRIES answers this code could not use, is the
     coordinator's at once; so is any question left for an hour (the store).

An answer is information: it starts nothing, approves nothing and changes no
ticket. Standard library only.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time

import answering

__all__ = ["GhostAsks", "parse"]

POLL_SECONDS, MAX_PER_PASS, TRIES = 30.0, 5, 3
MAX_TEXT, MAX_TICKET = 700, 6000
KEYS = frozenset({"kind", "text", "refs"})
_MSG_RE = re.compile(r"msg_[0-9a-hjkmnp-tv-z]{26}")
A_PERSONS = "It asks for something only a person may decide, so VECTOR does not answer it."
UNUSABLE = "VECTOR could not give an answer it can stand behind from the tickets it was shown."


def parse(answer, strict_object, shown: set, question: str) -> dict | None:
    """The model's one object, held to what it was shown: {kind, text}, or None."""
    data = strict_object(answer, KEYS)
    if data is None or data.get("kind") not in ("answer", "cannot") or not isinstance(data.get("text"), str) or not isinstance(data.get("refs"), list):
        return None
    text = " ".join(data["text"].split())
    if not 10 <= len(text) <= MAX_TEXT:
        return None
    if data["kind"] == "cannot":
        return {"kind": "cannot", "text": text}
    if not data["refs"] or any(ref not in shown for ref in data["refs"]):
        return None
    if answering.widens(question, text):
        return {"kind": "cannot", "text": A_PERSONS}
    return {"kind": "answer", "text": text}


class GhostAsks:
    """The lead's pass over the questions no ghost can answer."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.h, self.clock = lead, helpers, clock
        self.prompt = lead.ask_prompt
        self._tries: dict = {}
        self._done: set = set()
        self._read_said = None

    def waiting(self) -> list:
        status, page = self.lead.answering._store("GET", "/v1/asks?limit=10")
        # A store from before this answers 404: said once, never an error.
        ok = status == 200 and isinstance((page or {}).get("asks"), list)
        said = "ok" if ok else f"refused_{status}" if status else "unreachable"
        if said != self._read_said and (said != "ok" or self._read_said is not None):
            self.lead.log.say(event="ghost_asks", result=said, route="/v1/asks")
        self._read_said = said
        return [a for a in page["asks"] if isinstance(a, dict) and _MSG_RE.fullmatch(str(a.get("message_id") or "")) and a["message_id"] not in self._done] if ok else []

    def read(self, ask: dict) -> dict | None:
        """The model's answer from the blocks, checked; None when it gave none this code can use."""
        block, redact, tag = self.h["block"], self.h["redact"], secrets.token_hex(8)
        say = lambda data: redact(json.dumps(data, ensure_ascii=True))  # noqa: E731
        work = lambda data: {k: (v[:MAX_TICKET] if k == "ticket" and isinstance(v, str) else v) for k, v in (data or {}).items()}  # noqa: E731
        shown = {"asker", "asked"}
        user = block("THE GHOST'S QUESTION", redact(str(ask.get("question") or "")), tag)
        user += block("asker: THE TICKET OF THE GHOST THAT ASKS", say(work(ask.get("asker"))), tag)
        user += block("asked: THE TICKET IT ASKED (no ghost is on it)", say(work(ask.get("asked"))), tag)
        for n, part in enumerate([p for p in ask.get("parts") or [] if isinstance(p, dict)], 1):
            name = str(part.get("session") or "")
            shown.add(name)
            user += block(f"{name}: PART {n} OF THE TICKET IT ASKED" + (" (the asker's own)" if part.get("asker") else ""), say(part), tag)
        user += "\nNow answer with the one JSON object.\n"
        return parse(self.lead.gateway.respond(self.lead.ruled(self.prompt), user), self.h["strict_object"], shown, str(ask.get("question") or ""))

    def answer(self, ask: dict) -> str:
        """One question: what the store said of the lead's word (`answered`, `passed_on`), or `again`."""
        mid, words = ask["message_id"], str(ask.get("question") or "")
        if answering.widens(words) or answering.founders_only({"question": words}):
            said = {"kind": "cannot", "text": A_PERSONS}
        else:
            said = self.read(ask)
            if said is None:
                self._tries[mid] = self._tries.get(mid, 0) + 1
                if self._tries[mid] < TRIES:
                    self.lead.log.say(event="ghost_ask", result="again", tries=self._tries[mid])
                    return "again"
                said = {"kind": "cannot", "text": UNUSABLE}
        status, answer = self.lead.answering._store("POST", "/v1/asks/answer", {"schema": 1, "message_id": mid, "kind": said["kind"], "text": said["text"]})
        result = str((answer or {}).get("status") or "") if status == 200 else f"store_{status}"
        if status in (200, 404, 409):
            self._done.add(mid)
            self._tries.pop(mid, None)
        # Counts and kinds only, never a word of it.
        self.lead.log.say(event="ghost_ask", result=result, kind=said["kind"], parts=len(ask.get("parts") or []))
        return result

    def pass_once(self) -> int:
        return sum(1 for ask in self.waiting()[:MAX_PER_PASS] if self.answer(ask) in ("answered", "passed_on"))

    def run(self, stop: threading.Event) -> None:
        delay = 7.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="ghost_ask", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 600.0)
