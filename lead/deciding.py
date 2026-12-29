"""A ticket beside what the owner decided (docs/lead.md, "A ticket against a decision").

2026-12-23: the owner had asked for their own mail to be sorted, twice, and that stood among the company's decisions. A
ticket that narrowed another ticket asked to switch it off, two more were cut from that one, and each looked right to
whoever read it: the check, the Lead and VECTOR read a ticket by itself. So before a ticket's first start, and when the
Lead reads a stopped one, code looks whether it takes something away and shares its words with a decision
(`beside`: at most three, 28 of 2,970 tickets in two weeks), and only then a model is asked (prompts/beside.md).

    look(title, text)   None, or {"id", "date", "both"}: the decision it goes against. `both`: the lab's model and one of
                        another family each said so of the ticket's text and named the same decision, and the owner
                        decided it. Anything less (the title alone, one reading, no second one to be had) is a note.

`both` drops the ticket, by the ways a drop has: the tick never drops what the owner or another person asked for, nor
one opened again after such a drop. A note changes nothing: the decision's number and date stand on the ticket, for the ghost.
A decision's words are never repeated here, as a ticket may be public: its number and date alone.

The question was tried on those 28 tickets and 24 made up for it on 2026-12-23: read by title and text apart, the lab's
model found the two that were real and all twelve made up, and was wrong about two. Asked for one verdict, it found neither."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading

import passtime  # beside this file, here and in the image

SHARED, MOST, TEXT = 3, 3, 12_500        # words a title shares with a decision, decisions laid beside a ticket, characters of its text
MAX_TOKENS = 3000
KEPT = 500                             # tickets whose reading is remembered
KEYS = {"title_does", "text_does", "decisions"}
SAID = ("still so", "no longer so", "not about this")
# A title that takes something away, switches it or puts something in its place.
TAKES_RE = re.compile(r"(?i)\b(disable|enable|turn(?:s|ed)? (?:off|on)|switch(?:es|ed)? (?:off|on)|stays? (?:off|on)|keep .{0,60} (?:off|on)\b|remove|drop|stop|pause|"
                      r"retire|revert|undo|delete|no longer|bring back|take back|instead of|replace)\b")
_SAME = {"mailbox": "mail", "email": "mail", "inbox": "mail"}


def _stem(word: str) -> str:
    for end in ("ing", "ies", "es", "ed", "s"):
        if word.endswith(end) and len(word) - len(end) >= 4:
            return word[:-len(end)]
    return word


def _words(text: str) -> set:
    return {_SAME.get(_stem(word), _stem(word)) for word in re.findall(r"[a-z][a-z0-9-]{2,}", text.lower())}


# Words that say nothing of what a ticket is about.
_COMMON = _words("""the and for from with that its not are was when each all one two can has have into onto than then them they this these those
which while who why how what after before every same own new out off only ghost ghosts owner agent agents ticket tickets lab system show without
work run runs make makes made use uses add never always company companies test tests let keep first last say says read reads real any more less
until once where will must may set needs need change changes card time day days start starts bromigos brodec page pages screen screens their his
her our""")


def beside(decisions: list, title: str) -> list:
    """The decisions (company-rules.yml entries) code lays beside a ticket of this title, most shared words first."""
    if not TAKES_RE.search(title):
        return []
    said = _words(title) - _COMMON
    found = [(len(said & (_words(f"{d['rule']} {d['why']}") - _COMMON)), d) for d in decisions]
    return [d for shared, d in sorted(found, key=lambda pair: -pair[0]) if shared >= SHARED][:MOST]


def read_answer(raw, strict_object, offered: set) -> dict | None:
    """{decision's id: "text" or "title"} of those the ticket goes against, the text's word before the title's; None when it is no answer."""
    data = strict_object(re.sub(r"\A\s*<think>.*?</think>\s*", "", raw, flags=re.S), KEYS) if isinstance(raw, str) else None
    if data is None or not isinstance(data["decisions"], list):
        return None
    out = {}
    for row in data["decisions"]:
        if not isinstance(row, dict) or row.get("id") not in offered or row.get("after_title") not in SAID or row.get("after_text") not in SAID:
            return None
        if "no longer so" in (row["after_title"], row["after_text"]):
            out[row["id"]] = "text" if row["after_text"] == "no longer so" else "title"
    return out


class Deciding:
    def __init__(self, lead, helpers: dict):
        self.lead, self.h = lead, helpers
        self._read: dict = {}           # what the lab's model said of a ticket as it reads, and the second reading once it was had
        self._lock = threading.Lock()   # one ticket at a time: the second reading's plan keeps its state as it answers

    def look(self, title: str, text: str, key: str = "") -> dict | None:
        laid = beside(self.lead.decisions(), str(title or ""))
        if not laid:
            return None
        with self._lock:
            return self._look(laid, str(title), str(text or ""), key)

    def _look(self, laid: list, title: str, text: str, key: str) -> dict | None:
        by_id = {d["id"]: d for d in laid}
        about = hashlib.sha256(json.dumps([title, text, laid], sort_keys=True).encode()).hexdigest()
        kept = self._read.get(about)
        tag = secrets.token_hex(8)
        data = json.dumps({"ticket": {"title": title, "text": text[:TEXT]}, "decisions": [{k: d[k] for k in ("id", "date", "rule", "why")} for d in laid]}, ensure_ascii=True)
        user = self.h["block"]("TICKET AND DECISIONS", self.h["redact"](data), tag) + "\nNow answer with the one JSON object.\n"
        if kept is None:
            raw = self.lead.gateway.chat(self.lead.settings.local_model, self.lead.beside_prompt, user, max_tokens=MAX_TOKENS,
                                         seconds=passtime.lab_seconds(self.lead.settings))
            first = read_answer(raw, self.h["strict_object"], set(by_id))
            if first is None:
                self._say(key, "no_answer", laid)
                return None
            answered = getattr(self.lead.gateway, "chat_answered", None)
            kept = {"first": first, "by": answered() if callable(answered) else "", "second": None}
            while len(self._read) >= KEPT:
                self._read.pop(next(iter(self._read)))
            self._read[about] = kept
        first = kept["first"]
        if not first:
            self._say(key, "not_against", laid)
            return None
        # Only what the owner decided can end a ticket, and only by what its text asks for.
        ends = [id_ for id_, where in first.items() if where == "text" and by_id[id_]["source"].startswith("the owner")]
        if ends and kept["second"] is None:
            raw = self.lead.gateway.respond(self.lead.beside_prompt, user, purpose="unstick", others=True)
            if raw is not None and self.lead.gateway.second_reading(kept["by"]):
                kept["second"] = read_answer(raw, self.h["strict_object"], set(by_id)) or {}
        both = next((id_ for id_ in ends if (kept["second"] or {}).get(id_) == "text"), None)
        chosen = both or next(iter(sorted(first, key=lambda id_: first[id_] != "text")))
        self._say(key, "against" if both else "note", laid, decision=chosen, first=first[chosen],
                  second="none" if kept["second"] is None else kept["second"].get(chosen, "no"))
        return {"id": chosen, "date": by_id[chosen]["date"], "both": both is not None}

    def _say(self, key: str, result: str, laid: list, **more) -> None:
        self.lead.log.say(event="decision_beside", key=key, result=result, laid=[d["id"] for d in laid], **more)
