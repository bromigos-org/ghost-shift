"""The lead's lane of triage (docs/lead.md, "Triage"): routine proposals,
decided by the lead.

The tick decides by code which proposals are routine (policy.yml's
`triage:`) and lists them in the status feed (`for_lead`), which the lead
reads from the broker's mirror. For each one not decided before, the lead
reads it twice, a local model and the frontier, each answering `accept`,
`decline` or `ask` with a reason. Only when both agree to accept, or both to
decline, is that the decision; anything else goes to the owner, with why
(`agentlib/triage.py` `combine`, the same rule the tick knows). The decision
goes to the broker as a request of kind `triage`, which the tick checks
again by code and writes down before the tracker hears of it, as the lead's
own account. An accept puts the item in the backlog: it never starts work.

The lead holds no credential for the tracker; it decides words, never a
lane: what it may decide at all is the tick's to say.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time

POLL_SECONDS = 300.0
MAX_PER_PASS = 3                  # proposals read per pass: each is two model calls
DECISIONS = ("accept", "decline", "ask")
KEYS = {"decision", "reason", "question"}
# How sure the reading is, and what would make it surer: both or neither.
# A hint for the person who reads the reason, never a gate: `combine`
# does not see them (tests: `test_how_sure_never_decides`).
HINT_KEYS = frozenset({"sure", "would_raise"})
_KEY_RE = re.compile(r"(?:ghost|schedule)/[A-Za-z0-9._/-]{1,200}")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
FIELDS = ("title", "kind", "repo", "size", "rule", "what", "why", "if_accepted", "if_declined", "risk")


def parse_decision(answer, strict_object, text_ok) -> dict | None:
    """One reading's answer, strictly: {decision, reason, question}, the
    reason one or two sentences, a question only with `ask`; and `sure`
    (0 to 100) and `would_raise` (one line), or None for both when the
    answer leaves them out or gives them in another shape."""
    data = strict_object(answer, KEYS | HINT_KEYS, HINT_KEYS)
    if data is None or data["decision"] not in DECISIONS:
        return None
    if not text_ok(data["reason"], 300, 1) or "\n" in data["reason"] or not text_ok(data["question"], 200) or "\n" in data["question"]:
        return None
    if data["decision"] == "ask" and not data["question"].strip().endswith("?"):
        return None
    if data["decision"] != "ask" and data["question"]:
        return None
    sure, raise_ = data.get("sure"), data.get("would_raise")
    if not (isinstance(sure, int) and not isinstance(sure, bool) and 0 <= sure <= 100 and text_ok(raise_, 200) and "\n" not in raise_):
        sure, raise_ = None, None
    return {"decision": data["decision"], "reason": " ".join(data["reason"].split()), "question": " ".join(data["question"].split()),
            "sure": sure, "would_raise": " ".join(raise_.split()) if raise_ else None}


def hint(local: dict | None, frontier: dict | None, decision: str) -> str:
    """"N% sure; what would raise it: ..." of the reading whose words the
    decision carries (`combine`), or ''. Words for the reader only."""
    if local is None or frontier is None:
        return ""
    if decision == "ask":
        asked = [r for r in (frontier, local) if r["decision"] == "ask"]
        reading = asked[0] if asked else None
    else:
        reading = frontier
    if not reading or reading.get("sure") is None:
        return ""
    return f"{reading['sure']}% sure; what would raise it: {reading['would_raise'] or 'nothing named'}"


def with_hint(reason: str, words: str, most: int = 300) -> str:
    """The reason with the hint after it, within `most` characters: the
    reason is shortened first, never the hint's number."""
    if not words:
        return reason[:most]
    tail = f" ({words})"
    if len(tail) > most // 2:
        tail = tail[: most // 2 - 2] + "…)"
    room = most - len(tail)
    head = reason if len(reason) <= room else reason[: room - 1] + "…"
    return head + tail


def combine(local: dict | None, frontier: dict | None) -> tuple[str, str]:
    """Both readings agree to accept or to decline, or it is the owner's
    (`ask`) with why. The tick's code (`agentlib/triage.py` `combine`) is
    the same rule; this copy keeps the lead's image free of the engine."""
    if local is None or frontier is None:
        return "ask", "The lead could not read this proposal twice, so it is yours to decide."
    if local["decision"] == frontier["decision"] and frontier["decision"] in ("accept", "decline"):
        return frontier["decision"], frontier["reason"]
    if "ask" in (local["decision"], frontier["decision"]):
        asked = next(r for r in (frontier, local) if r["decision"] == "ask")
        return "ask", f"The lead isn't sure: {asked['question'] or asked['reason']}"
    return "ask", "The lead isn't sure: its two readings disagree on this one."


class Triage:
    """The lead's pass over the routine proposals in its feed."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        """`helpers`: the lead's own `block`, `strict_object`, `text_ok`,
        `one_line`, `redact`, `utc` and `max_title`, so the two speak alike."""
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.triage_prompt
        self._decided: set = set()
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        """The keys the lead decided before (its log), so a restart does not
        read a proposal twice. The tick refuses a second decision anyway."""
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "triage" and isinstance(entry.get("key"), str):
                        self._decided.add(entry["key"])
        except (OSError, UnicodeDecodeError):
            return

    def waiting(self) -> list:
        """The proposals in the feed's `for_lead` not decided yet, each of
        its shape."""
        feed = self.lead.broker.feed() or {}
        out = []
        for entry in feed.get("for_lead") or []:
            if (isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and entry["key"] not in self._decided
                    and isinstance(entry.get("repo"), str) and _REPO_RE.fullmatch(entry["repo"]) and isinstance(entry.get("title"), str)):
                out.append(entry)
        return out

    def read(self, entry: dict) -> tuple:
        """The two readings of one proposal, each None if it could not be had."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        tag = secrets.token_hex(8)
        data = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("PROPOSAL", data, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user)
            found["local"] = parse_decision(answer, strict_object, text_ok) if answer is not None else None

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.lead.gateway.respond(self.prompt, user)
        frontier = parse_decision(answer, strict_object, text_ok) if answer is not None else None
        thread.join(self.lead.settings.model_seconds + 5)
        return found.get("local"), frontier

    def decide(self, entry: dict) -> str:
        """One proposal: its two readings, the decision, the request to the
        broker. What the broker said (`queued`, `known`, or why not)."""
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        local, frontier = self.read(entry)
        decision, reason = combine(local, frontier)
        reason = one_line(redact(with_hint(reason, hint(local, frontier, decision))), 300) or "No reason given."
        title = one_line(redact(entry["title"]), max_title)
        if len(title) < 8:
            title = one_line(f"Proposal: {title}", max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "triage", "repo": entry["repo"], "title": title,
            "body": reason, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_triage", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "triage", "key": entry["key"], "decision": decision,
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._decided.add(entry["key"])
            self.lead.log.append(event="triage", time=utc(self.clock()), key=entry["key"], decision=decision, request_id=request["request_id"],
                                 local=(local or {}).get("decision"), frontier=(frontier or {}).get("decision"))
        self.lead.log.say(event="triage", result=taken, key=entry["key"], decision=decision)
        return taken

    def pass_once(self) -> int:
        """At most MAX_PER_PASS proposals; how many were decided."""
        done = 0
        for entry in self.waiting()[:MAX_PER_PASS]:
            if self.decide(entry) in ("queued", "known"):
                done += 1
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 30.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="triage", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
