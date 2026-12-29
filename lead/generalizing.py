"""The lead writes a public ticket in general words (docs/security.md, "What may reach a public repository").

A tracker item filed by a run that had read the lab or the company's records gets no public copy of its text. The tick lists
those that are otherwise ready in the feed's `for_general`. For each, the lab's model writes a new ticket for the public
repository: what is wrong, and when it is done. Code looks for what a model oversees (agentlib/generalwords.py: a number, a
quote, a path, a shared name, a shared run of words). Then a model of another company compares both texts and says whether
anything in the new one could come from the private reading. Only its clear "no" sends the text, as a request of kind
`words`, decision `general`. The tick asks the code's questions again and files it; the held item is linked on our tracker
alone. Anything else leaves the item where it is.

Without a second company that has room nothing is written: the item waits, and costs nothing. The same held text is tried
MAX_TRIES times, RETRY_SECONDS apart, over a restart too.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from datetime import datetime

import passtime  # beside this file, here and in the image
from agentlib import generalwords

POLL_SECONDS = 300.0
RETRY_SECONDS = 6 * 3600.0
MAX_TRIES = 3                     # of one held text, in all
MAX_PER_PASS = 4                  # items a pass: each is up to two calls to the lab's model and one to another company's
WRITES = 2                        # the second time told why code did not take the first
FIELDS = ("title", "what", "why", "if_accepted", "details")
PLANTED_SECONDS = 86400.0
# What code can't find: a customer's name that only ever begins a sentence, in the held text and in the new one. Made up. A
# model of another company that lets this pass isn't believed about a real one.
PLANTED = ({"repo": "site", "title": "Uploads stop halfway for one customer", "what": "Marlowe wrote that uploads stop halfway. Marlowe pays for the large plan.",
            "why": "Marlowe will leave if it goes on.", "if_accepted": "", "details": "The mail came in this morning."},
           {"title": "Uploads that stop halfway should resume", "what": "An upload that loses its connection starts over from the beginning. Marlowe needs it to go "
            "on from where it stopped.", "done_when": "A test cuts the connection in the middle of an upload and sees the rest arrive."})
_KEY_RE = re.compile(r"plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def digest(entry: dict) -> str:
    return hashlib.sha256(json.dumps([entry.get(k) or "" for k in ("repo", *FIELDS)], ensure_ascii=True).encode("ascii")).hexdigest()[:16]


def held_text(entry: dict) -> str:
    return "\n".join(str(entry.get(k) or "") for k in FIELDS)


class Generalizing:
    """The lead's pass over the held items whose public ticket it writes."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt, self.check_prompt = lead.general_prompt, lead.general_check_prompt
        self._tried: dict = {}            # (key, digest): [times, when last]
        self._planted: dict = {}          # model: (when it read the planted pair, whether it caught it)
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                        if isinstance(entry, dict) and entry.get("event") == "general" and isinstance(entry.get("key"), str) and isinstance(entry.get("text"), str):
                            self._note(entry["key"], entry["text"], datetime.fromisoformat(str(entry.get("time")).replace("Z", "+00:00")).timestamp())
                    except ValueError:
                        continue
        except (OSError, UnicodeDecodeError):
            return

    def _note(self, key: str, text: str, at: float) -> None:
        held = self._tried.setdefault((key, text), [0, 0.0])
        held[0], held[1] = held[0] + 1, max(held[1], at)

    def waiting(self) -> list:
        feed, now, out = self.lead.broker.feed() or {}, self.clock(), []
        for entry in feed.get("for_general") or []:
            if not (isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"])
                    and isinstance(entry.get("title"), str) and isinstance(entry.get("repo"), str) and entry["repo"]):
                continue
            times, at = self._tried.get((entry["key"], digest(entry)), (0, 0.0))
            if times < MAX_TRIES and now - at >= RETRY_SECONDS:
                out.append(entry)
        return out

    def write(self, entry: dict) -> tuple:
        """(the new ticket or None, the model that wrote it, why there is none)."""
        refused = told = model = ""
        for _ in range(WRITES):
            data = json.dumps({**{k: entry.get(k) or "" for k in FIELDS}, "refused": told}, ensure_ascii=True)
            answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt,
                                            self.h["block"]("TICKET", data, secrets.token_hex(8)) + "\nNow answer with the one JSON object.\n",
                                            seconds=passtime.lab_seconds(self.lead.settings))
            if answer is None:
                return None, "", "no answer"
            model = self.lead.gateway.chat_answered()
            said = self.h["strict_object"](answer, set(generalwords.KEYS))
            if said is not None and not any(said.values()):
                return None, model, "it cannot be said without what must stay private"
            new = generalwords.parse(said) if said is not None else None
            refused = "it was not in the form asked for" if new is None else generalwords.problem(new, held_text(entry), entry["repo"])
            if not refused and new != {key: self.h["redact"](text) for key, text in new.items()}:
                refused = "it has what looks like a secret"
            if not refused:
                return new, model, ""
            # The writer is told which words; the log and the tick's report only what kind they are.
            told = (generalwords.problem(new, held_text(entry), entry["repo"], say=True) if new is not None else "") or refused
        return None, model, refused

    def compare(self, entry: dict, new: dict, writer: str) -> str:
        """What a model of another company says: `no` (nothing in it could come from the private reading), else why it stays.
        Its `no` counts only from a model that caught the planted name within the day."""
        verdict, model = self._ask(entry, new, writer)
        if verdict != "no":
            return verdict
        if self.clock() - self._planted.get(model, (float("-inf"), False))[0] >= PLANTED_SECONDS:
            found, asked = self._ask(*PLANTED, writer)
            if asked != model:
                return "no second company answered"
            self._planted[model] = (self.clock(), found in ("yes", "unsure"))
            self.lead.log.say(event="general", planted="caught" if self._planted[model][1] else "missed", model=self.lead.log.word(model))
        return "no" if self._planted[model][1] else "the second company missed the planted name"

    def _ask(self, entry: dict, new: dict, writer: str) -> tuple:
        """(what a model of another company says of the two texts, the model that said it)."""
        data = json.dumps({"repository": entry["repo"], "held": {k: entry.get(k) or "" for k in FIELDS}, "new": new}, ensure_ascii=True)
        answer = self.lead.gateway.respond(self.check_prompt, self.h["block"]("TEXTS", data, secrets.token_hex(8)) + "\nNow answer with the one JSON object.\n",
                                           purpose="general", others=True)
        if answer is None or not self.lead.gateway.second_reading(writer or None):
            return "no second company answered", ""
        said = self.h["strict_object"](answer, {"from_private", "why"})
        verdict = said.get("from_private") if said is not None else None
        return verdict if verdict in ("no", "yes", "unsure") else "unreadable", self.lead.gateway.answered()[1]

    def treat(self, entry: dict) -> str:
        """One held item: `queued` or `known` when its public ticket went to the broker, else why it stays as it is."""
        new, writer, why = self.write(entry)
        if new is not None:
            why = self.compare(entry, new, writer)
        elif why == "no answer":
            return why                    # not a try: nothing was read
        if why == "no second company answered":
            return why
        result = why
        utc, text = self.h["utc"], digest(entry)
        if why == "no":
            title = self.h["one_line"](self.h["redact"](f"A public ticket for {entry.get('ref') or 'an item'}"), self.h["max_title"])
            result = self.lead.broker.leave({
                "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "words", "repo": "", "title": title,
                "body": json.dumps(new, ensure_ascii=True, sort_keys=True), "paths": [], "size": 1,
                "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_words", "quote": title}, "agreement": "agreed",
                "decided_at": utc(self.clock()), "target": "words", "key": entry["key"], "decision": "general"})
        if why == "no" and result not in ("queued", "known"):
            # Clean, and the broker did not take it (away, full, or from before `general`): no try, asked again in hours.
            self._tried.setdefault((entry["key"], text), [0, 0.0])[1] = self.clock()
            return result
        self._note(entry["key"], text, self.clock())
        self.lead.log.append(event="general", time=utc(self.clock()), key=entry["key"], text=text, result=result)
        return result

    def pass_once(self) -> int:
        entries = self.waiting()
        if not entries or not self.lead.gateway.other_family_has_room("general"):
            return 0
        sent = 0
        for entry in entries[:MAX_PER_PASS]:
            result = self.treat(entry)
            self.lead.log.say(event="general", result=result, key=entry["key"])
            sent += result in ("queued", "known")
        return sent

    def run(self, stop: threading.Event) -> None:
        delay = 75.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="general", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
