"""The lead names the repository of a tracker item that says none, and splits
one that belongs in several into one part per repository (docs/lead.md,
"Grooming the backlog").

The tick's grooming finds the items nothing holds but their repository (and
wording, which goes with it), and lists a few in the status feed
(`for_parts`), which the lead reads from the broker's mirror: with the item's
own repositories, or none, and then the repositories to choose from
(`parts_repos`) and those its words and files point to (`signs`), and what was
said on it since (`comments`). For each
one not split before, the lead's local model writes the parts: for each
repository a title, what changes in that repository only, and a "Done when"
for that part; none when nothing in any of them changes. A second reading
then says what of the item no part covers, in the item's own words, and the
parts are written again with that. What is left out even then goes with them
as it is, in the item's own words (`left`), and every part names it. One reading of the lab's is enough to name a repository: nothing
that can't be undone hangs on it. The frontier answers only from the second
try on, when the local model's answer could not be read. The parts
go to the broker as a request of kind `parts`, as JSON in its
body. The tick checks them by code (each names one of the item's own
repositories, every one is covered, the ticket standard, nothing private in
a public repository) and only then files each part as a sub-item of the
item. The lead holds no credential for the tracker; it writes words, never
a decision.

Each item is split once, unless the tick lists it again RESEND_SECONDS or
more after the lead sent its parts: the tick lists an item only while no
request of the lead for it waits at the broker and it was never split, so
listed again means the parts never arrived or were refused. Then they are
written and sent again, MAX_SENDS times an hour apart, and then once a day:
no item is given up. A try that sent nothing counts as one. Parts sent twice are
filed once: the tick answers a second request for one item as a duplicate,
and each part's key (`parts/<item>/<repo>`) is one item in the tracker.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time

import passtime  # beside this file, here and in the image
from wording import _KEY_RE, _seconds

POLL_SECONDS = 300.0
RESEND_SECONDS = 3600.0           # listed again this long after a send: the parts never arrived, or were refused
MAX_SENDS = 3                     # tries for one item at that pace
LATER_SECONDS = 86400.0           # and then one a day
MAX_PER_PASS = 3                  # items split per pass, unless the feed says the business's own (`parts_per_pass`): one or two model calls each
MOST_PER_PASS = 20                # the most a feed may ask for (business.yml `limits.lead_parts_per_pass`)
MIN_PARTS, MAX_PARTS = 2, 8       # an item's own repositories; the broker's MAX_LEAD_PARTS
MAX_MISSING, MIN_QUOTE = 6, 12    # what the second reading may name, and the least of the item's words that says anything
MAX_DONE = 360                    # of a "Done when": what the broker and the tick take (400, three sentences), with room for the tick's own (splitparts.SHOWN)
MAX_LEFT = 1200                   # of the item's words that go with the parts as they are
MAX_BODY = 8000                   # the broker's MAX_LEAD_BODY_CHARS
MAX_TOKENS = 3000                 # MAX_BODY in tokens, and room: at the gateway's 1,200 an answer of three parts is cut short
KEYS = {"parts"}
PART_KEYS = {"repo", "title", "what", "done_when"}
COMMENT = ("at", "by", "settles", "said")
FIELDS = ("ref", "repos", "signs", "title", "what", "why", "if_accepted", "details")


def _flat(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def comments(entry: dict, settling: bool = False) -> dict:
    """What was said on the ticket since, oldest first: when, by whom, and
    whether it settles what is built, which the tick decided by who wrote it.
    `settling`: only what does."""
    return {"comments": [{k: c.get(k) for k in COMMENT} for c in entry.get("comments") or [] if isinstance(c, dict) and isinstance(c.get("said"), str)
                         and (c.get("settles") is True or not settling)],
            "older_ones_left_out": entry.get("comments_left_out") or 0}


def parse_check(answer, entry: dict, strict_object) -> tuple | None:
    """The second reading, strictly: {"missing": ["the item's own words",
    ...], "needless": ["a repository", ...]} as (missing, needless), or None.
    A quote that is not in the item word for word, or in a comment that
    settles something, says nothing and is left out."""
    data = strict_object(answer, {"missing", "needless"})
    if data is None or not all(isinstance(data[k], list) and all(isinstance(q, str) for q in data[k]) for k in data) or len(data["missing"]) > MAX_MISSING:
        return None
    whole = _flat(" ".join([str(entry.get(k) or "") for k in ("title", "what", "why", "if_accepted", "details")] + [c["said"] for c in comments(entry, True)["comments"]]))
    return [" ".join(q.split())[:400] for q in data["missing"] if len(_flat(q)) >= MIN_QUOTE and _flat(q) in whole], data["needless"]


def _fitting(what: str, done: str) -> tuple:
    """A "Done when" of more than MAX_DONE characters or two sentences keeps its first whole ones; the
    others go to the part's text, so none is lost."""
    ends = [m.end() for m in re.finditer(r"[.!?](?= )", done)]
    if len(done) <= MAX_DONE and len(ends) < 2:
        return what, done
    at = max((end for end in ends[:2] if 20 <= end <= MAX_DONE), default=0)
    return (f"{what} It is done only when this holds too: {done[at:].strip()}", done[:at]) if at else (what, done)


def parse_parts(answer, repos: list, strict_object, text_ok, choices=()) -> list | None:
    """One answer, strictly: {"parts": [{"repo", "title", "what",
    "done_when"}, ...]}, exactly one part for each of `repos` and no other,
    or, for an item with none, at most one for each of `choices` (none at
    all: it changes no repository), each field of its size, or None. A
    "Done when" written with those words in front loses them."""
    data = strict_object(answer, KEYS)
    if data is None or not isinstance(data["parts"], list) or not (MIN_PARTS if repos else 0) <= len(data["parts"]) <= MAX_PARTS:
        return None
    out = []
    for part in data["parts"]:
        if not isinstance(part, dict) or set(part) != PART_KEYS or not all(isinstance(part[k], str) for k in PART_KEYS):
            return None
        title, what, done = " ".join(part["title"].split()), part["what"].strip(), " ".join(part["done_when"].split())
        if done.lower().startswith("done when"):
            done = done[9:].lstrip(" :")
        first = next((p for p in out if p["repo"] == part["repo"]), None)
        if first is None:
            out.append({"repo": part["repo"], "title": title, "what": what, "done_when": done})
        else:                      # two pieces of work in one repository are one part of it: one ghost, one pull request
            first["what"], first["done_when"] = f"{first['what']} {what}", f"{first['done_when'].rstrip('. ')}. {done}"
    for part in out:
        part["what"], part["done_when"] = _fitting(part["what"], part["done_when"])
        if not (text_ok(part["title"], 200, 8) and text_ok(part["what"], 2000, 20) and text_ok(part["done_when"], MAX_DONE, 20)):
            return None
    if repos and len(out) < MIN_PARTS:
        return None
    named = [p["repo"] for p in out]
    if repos and (sorted(named) != sorted(repos) or len(set(repos)) != len(repos)) or not repos and (len(set(named)) != len(named) or not set(named) <= set(choices)):
        return None
    return out


class Splitting:
    """The lead's pass over the items it splits into parts."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt, self.check_prompt = lead.parts_prompt, lead.parts_check_prompt
        self._split: dict = {}            # key: [tries, when the last was]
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
        """Not split yet, or tried and listed again long enough after:
        RESEND_SECONDS, and from MAX_SENDS tries on LATER_SECONDS."""
        held = self._split.get(key)
        return held is None or self.clock() - held[1] >= (RESEND_SECONDS if held[0] < MAX_SENDS else LATER_SECONDS)

    def choices(self, entry: dict) -> list:
        """The repositories the lead may choose from for an item that names
        none: [{repo, about, words, public}], no public one for a private item."""
        found = (self.lead.broker.feed() or {}).get("parts_repos")
        return [e for e in (found if isinstance(found, list) else []) if isinstance(e, dict) and isinstance(e.get("repo"), str)
                and not (entry.get("private") is True and e.get("public") is not False)]

    def waiting(self) -> list:
        feed = self.lead.broker.feed() or {}
        return [entry for entry in feed.get("for_parts") or []
                if isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and self.due(entry["key"])
                and isinstance(entry.get("title"), str) and isinstance(entry.get("repos"), list)
                and isinstance(entry.get("comments"), list)          # not read: the ticket waits, it is not split without them
                and all(isinstance(r, str) for r in entry["repos"])
                and (MIN_PARTS <= len(entry["repos"]) <= MAX_PARTS or not entry["repos"] and self.choices(entry))]

    def _ask(self, prompt: str, blocks: dict, read, paid: bool):
        """What `read` makes of the local model's answer, and where that
        can't be read and `paid` says so, of the frontier's; or None."""
        tag = secrets.token_hex(8)
        user = "\n".join(self.h["block"](name, json.dumps(data, ensure_ascii=True), tag) for name, data in blocks.items()) + "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.chat(self.lead.settings.local_model, prompt, user, max_tokens=MAX_TOKENS, seconds=passtime.lab_seconds(self.lead.settings))
        found = read(answer) if answer is not None else None
        if found is None and paid:
            answer = self.lead.gateway.respond(prompt, user)
            found = read(answer) if answer is not None else None
        return found

    def write(self, entry: dict) -> tuple:
        """(the parts of one item, '') or (None, why). Written once more
        when the second reading finds words of the item no part covers."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        paid, choices = entry["key"] in self._split, [] if entry["repos"] else self.choices(entry)
        blocks = {"ITEM": {k: entry.get(k) for k in FIELDS}, "COMMENTS": comments(entry)}
        known = {e["repo"]: e for e in self.choices({})}
        blocks["REPOSITORIES"] = choices or [known.get(r, {"repo": r}) for r in entry["repos"]]
        before: tuple = (None, [])            # the parts of the first writing, and what they left out
        for _ in range(2):
            parts = self._ask(self.prompt, blocks, lambda a: parse_parts(a, entry["repos"], strict_object, text_ok, [e["repo"] for e in choices]), paid)
            if parts is None and before[0]:
                parts, missing = before
                break
            if not parts:
                return parts, "" if parts is not None else "unreadable"
            # Only what settles something: work the parts lack because a ghost called it done is found missing here.
            checked = self._ask(self.check_prompt, {"ITEM": blocks["ITEM"], "COMMENTS": comments(entry, True), "REPOSITORIES": blocks["REPOSITORIES"], "PARTS": parts},
                                lambda a: parse_check(a, entry, strict_object), paid)
            if checked is None and before[0]:
                parts, missing = before
                break
            if checked is None:
                return None, "unchecked"
            missing, needless = checked
            if choices:                # the lead's own choice alone: the item's repositories were somebody's
                parts = [p for p in parts if p["repo"] not in needless] or parts
            if not missing:
                return parts, ""
            blocks |= {"YOUR LAST ANSWER": {"parts": parts}, "LEFT OUT LAST TIME": missing}
            before = (parts, missing)
        # A day's more waiting would lose more than it finds: each part carries what is left, and so does the item's comment.
        parts[0]["left"] = "; ".join(f'"{q}"' for q in missing)[:MAX_LEFT]
        return parts, ""

    def send(self, entry: dict) -> str:
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        parts, why = self.write(entry)
        if parts is not None:
            parts = [{"repo": p["repo"], "title": one_line(redact(p["title"]), 200), "what": redact(p["what"])[:2000],
                      "done_when": one_line(redact(p["done_when"]), 400), **({"left": one_line(redact(p["left"]), MAX_LEFT)} if p.get("left") else {})} for p in parts]
        body = json.dumps(parts, ensure_ascii=False) if parts is not None else ""
        if parts is None or len(body) > MAX_BODY:
            self._sent(entry["key"], self.clock())           # a try: the next is an hour later, not the next pass
            self.lead.log.say(event="parts", result=why or "too-long", key=entry["key"])
            return why or "too-long"
        title = one_line(redact(f"Parts of {entry.get('ref') or 'an item'}: {entry['title']}"), max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "parts", "repo": "", "title": title,
            "body": body, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_parts", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "parts", "key": entry["key"], "decision": "parts",
        }
        taken = self.lead.broker.leave(request)
        self._sent(entry["key"], self.clock())
        if taken in ("queued", "known"):
            self.lead.log.append(event="parts", time=utc(self.clock()), key=entry["key"], request_id=request["request_id"])
        self.lead.log.say(event="parts", result=taken, key=entry["key"])
        return taken

    def per_pass(self) -> int:
        """Items split in one pass: the business's own number when the feed
        says it (1 to MOST_PER_PASS), else MAX_PER_PASS."""
        asked = (self.lead.broker.feed() or {}).get("parts_per_pass")
        return asked if isinstance(asked, int) and not isinstance(asked, bool) and 1 <= asked <= MOST_PER_PASS else MAX_PER_PASS

    def pass_once(self) -> int:
        done = 0
        for entry in self.waiting()[:self.per_pass()]:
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
