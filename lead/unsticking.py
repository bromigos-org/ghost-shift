"""The lead's moves on stopped tickets (docs/lead.md, "Moving stopped work on").

The tick lists the tickets it stopped that the lead may move in the status
feed (`for_unstick`, at most twelve), each with why it stopped, the reviewer's
last findings and the moves allowed. For each ticket not read in this
window, two readings, the local model and the frontier, each answer one
move (`rule`, `narrow`, `writer`, `drop`) with its words. When both name the
same move, the lead sends a request of kind `unstick` in the frontier's
words; the tick checks it again by code before anything changes
(agentlib/unstickplan.py) and writes it down first.

Two readings that disagree change nothing in that window; the ticket is
read again in the next. After DISAGREE_WINDOWS such window (one) for one ticket
the frontier's reading stands alone, so every stopped ticket ends in a move:
a person is never the answer.

The lead holds no credential for GitHub or the tracker; it writes words,
never a decision.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time

POLL_SECONDS = 300.0
MAX_PER_PASS = 6                  # tickets read per pass: each is two model calls (2 until 3 Dec 2026, the related change)
DISAGREE_WINDOWS = 1              # windows of disagreeing readings before the frontier's stands (2 until 3 Dec 2026, the related change)
MOVES = ("rule", "narrow", "writer", "drop", "open")
KEYS = {"move", "why", "done_when", "title"}
FIELDS = ("card", "class", "title", "text", "stop", "findings", "reviews", "starts", "writer", "moves", "refiled")
_KEY_RE = re.compile(r"unstick/([A-Za-z0-9._-]{1,100}#[0-9]{1,9})/[0-9]{8}T[0-9]{2}")


def parse_reading(answer, strict_object, text_ok, entry: dict) -> dict | None:
    """One reading's answer, strictly: {move, why, done_when, title}; a move
    the ticket allows; the why one line of 20 to 300 characters; a "Done
    when" for a narrow or a drop, and a title for a drop. None for anything
    else. The tick checks the words again (`unstick.parse_body`)."""
    data = strict_object(answer, KEYS)
    if data is None or data["move"] not in MOVES or data["move"] not in (entry.get("moves") or []):
        return None
    if not all(isinstance(data[k], str) and "\n" not in data[k] for k in ("why", "done_when", "title")) or not text_ok(data["why"], 300, 20):
        return None
    if (data["move"] in ("narrow", "drop") or data["title"]) and not text_ok(data["done_when"], 400, 20):
        return None
    if data["move"] == "drop" and not text_ok(data["title"], 120, 8):
        return None
    if data["done_when"] and not data["title"] and data["move"] in ("rule", "writer"):
        return None
    return {k: " ".join(data[k].split()) for k in ("move", "why", "done_when", "title")}


def combine(local: dict | None, frontier: dict | None) -> dict | None:
    """The move both readings name, in the frontier's words, or None."""
    if local is None or frontier is None or local["move"] != frontier["move"]:
        return None
    return dict(frontier)


class Unsticking:
    """The lead's pass over the stopped tickets in its feed."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.unstick_prompt
        self._read: set = set()
        self._disagreed: dict = {}
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        """The keys read before and the disagreements per ticket (its log), so
        a restart neither reads a ticket twice in a window nor forgets."""
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "unstick" and isinstance(entry.get("key"), str):
                        self._read.add(entry["key"])
                        if entry.get("result") == "unsure":
                            self._count(entry["key"])
        except (OSError, UnicodeDecodeError):
            return

    def _count(self, key: str) -> int:
        found = _KEY_RE.fullmatch(key)
        card = found.group(1) if found else key
        seen = self._disagreed.setdefault(card, set())
        seen.add(key)
        return len(seen)

    def waiting(self) -> list:
        feed = self.lead.broker.feed() or {}
        return [entry for entry in feed.get("for_unstick") or []
                if isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and entry["key"] not in self._read
                and isinstance(entry.get("title"), str) and isinstance(entry.get("moves"), list)]

    def read(self, entry: dict) -> tuple:
        """The two readings of one ticket, each None if it could not be had."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        tag = secrets.token_hex(8)
        ticket = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("TICKET", self.h["redact"](ticket), tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user)
            found["local"] = parse_reading(answer, strict_object, text_ok, entry) if answer is not None else None

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.lead.gateway.respond(self.prompt, user)
        frontier = parse_reading(answer, strict_object, text_ok, entry) if answer is not None else None
        thread.join(self.lead.settings.model_seconds + 5)
        return found.get("local"), frontier

    def move(self, entry: dict) -> str:
        """One ticket: its two readings and, when they agree (or the frontier
        alone after DISAGREE_WINDOWS windows of disagreement), the request to
        the broker. What the broker said, or `unsure`."""
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        local, frontier = self.read(entry)
        agreed = combine(local, frontier)
        how = "agreed"
        if agreed is None and frontier is not None and len(self._disagreed.get(entry.get("card") or "", ())) >= DISAGREE_WINDOWS:
            agreed, how = frontier, "frontier"
        if agreed is None:
            self._read.add(entry["key"])
            self._count(entry["key"])
            self.lead.log.append(event="unstick", time=utc(self.clock()), key=entry["key"], result="unsure",
                                 local=(local or {}).get("move"), frontier=(frontier or {}).get("move"))
            self.lead.log.say(event="unstick", result="unsure", key=entry["key"])
            return "unsure"
        title = one_line(redact(f"Stopped {entry.get('card') or ''}: {entry['title']}"), max_title)
        if len(title) < 8:
            title = one_line(f"Stopped: {title}", max_title)
        if agreed["move"] == "narrow" and (entry.get("task_card") != entry.get("card")
                or not re.fullmatch(r"[0-9a-f]{32}", str(entry.get("task_hash") or ""))
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", str(entry.get("task_at") or ""))):
            return "unsure"
        words = json.dumps({"why": one_line(redact(agreed["why"]), 300), "done_when": one_line(redact(agreed["done_when"]), 400),
                            "title": one_line(redact(agreed["title"]), 120),
                            **({key: entry.get(key) for key in ("task_card", "task_hash", "task_at")}
                               if agreed["move"] == "narrow" else {})}, ensure_ascii=True)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "unstick", "repo": "", "title": title,
            "body": words, "paths": [], "size": 1, "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_unstick", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "unstick", "key": entry["key"], "decision": agreed["move"],
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._read.add(entry["key"])
            self.lead.log.append(event="unstick", time=utc(self.clock()), key=entry["key"], move=agreed["move"], how=how,
                                 request_id=request["request_id"])
        self.lead.log.say(event="unstick", result=taken, key=entry["key"], move=agreed["move"], how=how)
        return taken

    def pass_once(self) -> int:
        done = 0
        for entry in self.waiting()[:MAX_PER_PASS]:
            if self.move(entry) in ("queued", "known", "unsure"):
                done += 1
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 90.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="unstick", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
