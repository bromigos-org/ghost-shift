"""The lead splits a tracker item that names several repositories into one
part per repository (docs/lead.md, "Grooming the backlog").

The tick's grooming finds the items whose only hold is that they carry two
or more `repo:` labels, and lists a few in the status feed (`for_parts`),
which the lead reads from the broker's mirror. For each one not split
before, the lead's local model writes the parts (the frontier when the local
model's answer cannot be read): for each of the item's repositories a title,
what changes in that repository only, and a "Done when" for that part. They
go to the broker as a request of kind `parts`, the parts as JSON in its
body. The tick checks them by code (each names one of the item's own
repositories, every one is covered, the ticket standard, nothing private in
a public repository) and only then files each part as a sub-item of the
item. The lead holds no credential for the tracker; it writes words, never
a decision.

Each item is split once, unless the tick lists it again RESEND_SECONDS or
more after the lead sent its parts: the tick lists an item only while no
request of the lead for it waits at the broker and it was never split, so
listed again means the parts never arrived or were refused. Then they are
written and sent again, at most MAX_SENDS times in all. Parts sent twice are
filed once: the tick answers a second request for one item as a duplicate,
and each part's key (`parts/<item>/<repo>`) is one item in the tracker.
"""

from __future__ import annotations

import json
import secrets
import threading
import time

from wording import _KEY_RE, _seconds

POLL_SECONDS = 300.0
RESEND_SECONDS = 3600.0           # listed again this long after a send: the parts never arrived, or were refused
MAX_SENDS = 3                     # parts sent for one item, in all
MAX_PER_PASS = 3                  # items split per pass: each is one or two model calls
MIN_PARTS, MAX_PARTS = 2, 8       # the broker's MIN_LEAD_PARTS, MAX_LEAD_PARTS
MAX_BODY = 8000                   # the broker's MAX_LEAD_BODY_CHARS
KEYS = {"parts"}
PART_KEYS = {"repo", "title", "what", "done_when"}
FIELDS = ("ref", "repos", "title", "what", "why", "if_accepted", "details")


def parse_parts(answer, repos: list, strict_object, text_ok) -> list | None:
    """One answer, strictly: {"parts": [{"repo", "title", "what",
    "done_when"}, ...]}, exactly one part for each of `repos` and no other,
    each field of its size, or None. A "Done when" written with those words
    in front loses them."""
    data = strict_object(answer, KEYS)
    if data is None or not isinstance(data["parts"], list) or not MIN_PARTS <= len(data["parts"]) <= MAX_PARTS:
        return None
    out = []
    for part in data["parts"]:
        if not isinstance(part, dict) or set(part) != PART_KEYS or not all(isinstance(part[k], str) for k in PART_KEYS):
            return None
        title, what, done = " ".join(part["title"].split()), part["what"].strip(), " ".join(part["done_when"].split())
        if done.lower().startswith("done when"):
            done = done[9:].lstrip(" :")
        if not (text_ok(title, 200, 8) and text_ok(what, 2000, 20) and text_ok(done, 400, 20)):
            return None
        out.append({"repo": part["repo"], "title": title, "what": what, "done_when": done})
    if sorted(p["repo"] for p in out) != sorted(repos) or len(set(repos)) != len(repos):
        return None
    return out


class Splitting:
    """The lead's pass over the items it splits into parts."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.parts_prompt
        self._split: dict = {}            # key: [parts sent, when the last were sent]
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "parts" and isinstance(entry.get("key"), str):
                        self._sent(entry["key"], _seconds(entry.get("time")))
        except (OSError, UnicodeDecodeError):
            return

    def _sent(self, key: str, at: float) -> None:
        held = self._split.setdefault(key, [0, 0.0])
        held[0], held[1] = held[0] + 1, max(held[1], at)

    def due(self, key: str) -> bool:
        """Not split yet, or split and listed again long enough after
        (RESEND_SECONDS), fewer than MAX_SENDS times."""
        held = self._split.get(key)
        return held is None or (held[0] < MAX_SENDS and self.clock() - held[1] >= RESEND_SECONDS)

    def waiting(self) -> list:
        feed = self.lead.broker.feed() or {}
        return [entry for entry in feed.get("for_parts") or []
                if isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and self.due(entry["key"])
                and isinstance(entry.get("title"), str) and isinstance(entry.get("repos"), list)
                and MIN_PARTS <= len(entry["repos"]) <= MAX_PARTS and all(isinstance(r, str) for r in entry["repos"])]

    def write(self, entry: dict) -> list | None:
        """The parts of one item: the local model's, else the frontier's."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        tag = secrets.token_hex(8)
        data = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("ITEM", data, tag) + "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user)
        parts = parse_parts(answer, entry["repos"], strict_object, text_ok) if answer is not None else None
        if parts is None:
            answer = self.lead.gateway.respond(self.prompt, user)
            parts = parse_parts(answer, entry["repos"], strict_object, text_ok) if answer is not None else None
        return parts

    def send(self, entry: dict) -> str:
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        parts = self.write(entry)
        if parts is not None:
            parts = [{"repo": p["repo"], "title": one_line(redact(p["title"]), 200), "what": redact(p["what"])[:2000],
                      "done_when": one_line(redact(p["done_when"]), 400)} for p in parts]
        body = json.dumps(parts, ensure_ascii=False) if parts is not None else ""
        if parts is None or len(body) > MAX_BODY:
            self.lead.log.say(event="parts", result="unreadable", key=entry["key"])
            return "unreadable"
        title = one_line(redact(f"Parts of {entry.get('ref') or 'an item'}: {entry['title']}"), max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "parts", "repo": "", "title": title,
            "body": body, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_parts", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "parts", "key": entry["key"], "decision": "parts",
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._sent(entry["key"], self.clock())
            self.lead.log.append(event="parts", time=utc(self.clock()), key=entry["key"], request_id=request["request_id"])
        self.lead.log.say(event="parts", result=taken, key=entry["key"])
        return taken

    def pass_once(self) -> int:
        done = 0
        for entry in self.waiting()[:MAX_PER_PASS]:
            if self.send(entry) in ("queued", "known"):
                done += 1
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 60.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="parts", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
