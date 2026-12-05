"""The lead's card keeper (docs/lead.md, "Keeping the cards true").

The tick lists the owner's Needs-you and Proposed cards that are due for a
reading in the status feed (`for_keeper`, at most six), each with the merged
pull requests most likely to have settled it; the lead reads them from the
broker's mirror. For each card not read in this window, two readings, the
local model and the frontier, each answer a verdict (`done`, `agent`,
`owner`, `not_yet`) with one line. Only when both agree (on the same pull
request for `done`) does the lead send a request of kind `keep`; the tick
checks it again by code before anything changes (agentlib/keepplan.py),
and writes it down first. Two readings that disagree change nothing: the
card is read again in the next window.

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
MAX_PER_PASS = 3                  # cards read per pass: each is two model calls
VERDICTS = ("done", "agent", "owner", "not_yet")
KEYS = {"verdict", "line", "evidence", "lane"}
FIELDS = ("card", "source", "lane", "title", "text", "kind", "labels", "created_at", "updated_at", "untouched", "may_take", "last")
_KEY_RE = re.compile(r"keep/(?:[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9})/[0-9]{8}T[0-9]{2}")
_REF_RE = re.compile(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}")


def parse_reading(answer, strict_object, text_ok, entry: dict) -> dict | None:
    """One reading's answer, strictly: {verdict, line, evidence, lane}; a
    `done` names a pull request of the card's own evidence, an `agent` a
    lane (and only when the card may be taken), the line one line of 12 to
    300 characters. None for anything else."""
    data = strict_object(answer, KEYS)
    if data is None or data["verdict"] not in VERDICTS or not text_ok(data["line"], 300, 12) or "\n" in data["line"]:
        return None
    if not isinstance(data["evidence"], str) or not isinstance(data["lane"], str):
        return None
    offered = {e.get("ref") for e in entry.get("evidence") or [] if isinstance(e, dict)}
    if data["verdict"] == "done":
        if not _REF_RE.fullmatch(data["evidence"]) or data["evidence"] not in offered:
            return None
    elif data["evidence"]:
        return None
    if data["verdict"] == "agent":
        if data["lane"] not in ("coordinator", "lead") or entry.get("may_take") is not True:
            return None
        if data["lane"] == "lead" and entry.get("lane") != "proposed":
            data["lane"] = "coordinator"
    elif data["lane"]:
        return None
    return {"verdict": data["verdict"], "line": " ".join(data["line"].split()), "evidence": data["evidence"], "lane": data["lane"]}


def combine(local: dict | None, frontier: dict | None) -> dict | None:
    """The reading both agree on, in the frontier's words, or None: the
    same verdict, the same pull request for `done`; for `agent`, the
    coordinator unless both name the lead."""
    if local is None or frontier is None or local["verdict"] != frontier["verdict"]:
        return None
    if frontier["verdict"] == "done" and local["evidence"] != frontier["evidence"]:
        return None
    out = dict(frontier)
    if out["verdict"] == "agent" and local["lane"] != frontier["lane"]:
        out["lane"] = "coordinator"
    return out


class Keeping:
    """The lead's pass over the owner's cards in its feed."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.keep_prompt
        self._read: set = set()
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        """The keys read before (its log), so a restart does not read a card
        twice in one window."""
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "keep" and isinstance(entry.get("key"), str):
                        self._read.add(entry["key"])
        except (OSError, UnicodeDecodeError):
            return

    def waiting(self) -> list:
        feed = self.lead.broker.feed() or {}
        return [entry for entry in feed.get("for_keeper") or []
                if isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and entry["key"] not in self._read
                and isinstance(entry.get("title"), str)]

    def read(self, entry: dict) -> tuple:
        """The two readings of one card, each None if it could not be had."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        tag = secrets.token_hex(8)
        card = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        evidence = json.dumps(entry.get("evidence") or [], ensure_ascii=True)
        user = self.h["block"]("CARD", card, tag) + "\n" + self.h["block"]("EVIDENCE", evidence, tag) + "\nNow answer with the one JSON object.\n"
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

    def keep(self, entry: dict) -> str:
        """One card: its two readings and, when they agree, the request to
        the broker. What the broker said, or `unsure`."""
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        local, frontier = self.read(entry)
        agreed = combine(local, frontier)
        if agreed is None:
            # Two readings that disagree change nothing; the next window reads it again.
            self._read.add(entry["key"])
            self.lead.log.append(event="keep", time=utc(self.clock()), key=entry["key"], result="unsure",
                                 local=(local or {}).get("verdict"), frontier=(frontier or {}).get("verdict"))
            self.lead.log.say(event="keep", result="unsure", key=entry["key"])
            return "unsure"
        title = one_line(redact(f"Card {entry.get('card') or ''}: {entry['title']}"), max_title)
        if len(title) < 8:
            title = one_line(f"Card: {title}", max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "keep", "repo": "", "title": title,
            "body": one_line(redact(agreed["line"]), 300), "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_keep", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "keep", "key": entry["key"], "decision": agreed["verdict"],
            "evidence": agreed["evidence"], "lane": agreed["lane"],
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._read.add(entry["key"])
            self.lead.log.append(event="keep", time=utc(self.clock()), key=entry["key"], verdict=agreed["verdict"], request_id=request["request_id"])
        self.lead.log.say(event="keep", result=taken, key=entry["key"], verdict=agreed["verdict"])
        return taken

    def pass_once(self) -> int:
        done = 0
        for entry in self.waiting()[:MAX_PER_PASS]:
            if self.keep(entry) in ("queued", "known", "unsure"):
                done += 1
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 60.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="keep", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
