"""The lead writes the missing "Done when" line of a tracker item (docs/lead.md,
"Grooming the backlog").

The tick's grooming finds the items that would be ready for a ghost but do
not say how anyone can tell they are finished, and lists a few in the status
feed (`for_words`), which the lead reads from the broker's mirror. For each
one not written before, the lead's local model writes one line (the frontier
when the local model's answer cannot be read); it goes to the broker as a
request of kind `words`. The tick checks the line by code (its shape, that it
names a check, nothing private) and only then does the broker append it to
the item, while the item still has none. The lead holds no credential for
the tracker; it writes words, never a decision.

Each item is written once, unless the tick lists it again RESEND_SECONDS or
more after the lead sent its line: the tick lists an item only while no
request of the lead for it waits at the broker and its text still says no
"Done when", so listed again means the line never arrived (a broker restart
without its state file forgot it) or was refused. Then it is written and
sent again, at most MAX_SENDS times in all. A line sent twice is added once:
the tick answers a second request for one item as a duplicate, and the
broker appends only while the item has none.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from datetime import datetime

import passtime  # beside this file, here and in the image

POLL_SECONDS = 300.0
RESEND_SECONDS = 3600.0           # listed again this long after a send: the line never arrived, or was refused
MAX_SENDS = 3                     # lines sent for one item, in all
MAX_PER_PASS = 12                 # items written per pass: each is one or two calls to the lab's model (4 until 2 Dec 2026)
KEYS = {"done_when"}
FIELDS = ("ref", "repo", "title", "what", "why", "if_accepted", "details")
_KEY_RE = re.compile(r"plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def parse_line(answer, strict_object, text_ok) -> str | None:
    """One answer, strictly: {"done_when": one line of 20 to 400 characters
    that does not start with the words "Done when"}, or None."""
    data = strict_object(answer, KEYS)
    if data is None or not text_ok(data["done_when"], 400, 20) or "\n" in data["done_when"]:
        return None
    line = " ".join(data["done_when"].split())
    line = re.sub(r"^done when\s*:?\s*", "", line, flags=re.I)
    return line if len(line) >= 20 else None


def _seconds(value) -> float:
    """A log line's time (`2026-12-01T00:10:41Z`) in seconds; 0 for none."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


class Wording:
    """The lead's pass over the items whose "Done when" it writes."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.words_prompt
        self._written: dict = {}          # key: [lines sent, when the last was sent]
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "words" and isinstance(entry.get("key"), str):
                        self._sent(entry["key"], _seconds(entry.get("time")))
        except (OSError, UnicodeDecodeError):
            return

    def _sent(self, key: str, at: float) -> None:
        held = self._written.setdefault(key, [0, 0.0])
        held[0], held[1] = held[0] + 1, max(held[1], at)

    def due(self, key: str) -> bool:
        """Not written yet, or written and listed again long enough after
        (RESEND_SECONDS), fewer than MAX_SENDS times."""
        held = self._written.get(key)
        return held is None or (held[0] < MAX_SENDS and self.clock() - held[1] >= RESEND_SECONDS)

    def waiting(self) -> list:
        feed = self.lead.broker.feed() or {}
        return [entry for entry in feed.get("for_words") or []
                if isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and self.due(entry["key"])
                and isinstance(entry.get("title"), str)]

    def write(self, entry: dict) -> str | None:
        """The line for one item: the local model's, else the frontier's."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        tag = secrets.token_hex(8)
        data = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("ITEM", data, tag) + "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user, seconds=passtime.lab_seconds(self.lead.settings))
        line = parse_line(answer, strict_object, text_ok) if answer is not None else None
        if line is None:
            answer = self.lead.gateway.respond(self.prompt, user)
            line = parse_line(answer, strict_object, text_ok) if answer is not None else None
        return line

    def send(self, entry: dict) -> str:
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        line = self.write(entry)
        if line is None:
            self.lead.log.say(event="words", result="unreadable", key=entry["key"])
            return "unreadable"
        line = one_line(redact(line), 400)
        title = one_line(redact(f"Done when for {entry.get('ref') or 'an item'}: {entry['title']}"), max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "words", "repo": "", "title": title,
            "body": line, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_words", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "words", "key": entry["key"], "decision": "done_when",
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._sent(entry["key"], self.clock())
            self.lead.log.append(event="words", time=utc(self.clock()), key=entry["key"], request_id=request["request_id"])
        self.lead.log.say(event="words", result=taken, key=entry["key"])
        return taken

    def pass_once(self) -> int:
        done = 0
        for entry in self.waiting()[:MAX_PER_PASS]:
            if self.send(entry) in ("queued", "known"):
                done += 1
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 45.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="words", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
