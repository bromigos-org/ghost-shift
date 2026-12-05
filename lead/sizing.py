"""The size check, in the lead (docs/how-it-works.md, "The size check";
the engine's side is scripts/agentlib/sizecheck.py).

The tick lists in the status feed (`size_check`) the tickets it holds before
their first start, and the ones the reviewer sent back for the last time.
The lead reads each once with the local model through the gateway: is this
one outcome a ghost can finish in one attempt, with one proof that it is
done? If not, which 2 to 4 smaller tickets, in the order they must land? Is
it the same outcome as one of the tickets the tick offered? After the
reviews: is there a narrower ticket that would pass?

With the plan-review trial on (settings `trial_review`), a
second model reads the plan of every split, and of every high-risk ticket
whatever the reading, and its verdict ({model, verdict, reason}) goes with
the answer as `trial`, for the tick to keep on the Split line and the retro
to measure. It never changes the reading or what the tick decides.

It sends the model's one JSON object to the broker as a request of kind
`size`, as it read it; or `unknown` with why, when the answer could not be
read (the tick then starts the ticket as it is, or hands it to a person as
before). The tick decides everything by code; this only reads.

The lead holds no credential for GitHub or the tracker. Kept free of the
engine: the image carries this file, the lead and responses.py only.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time

POLL_SECONDS = 120.0
MAX_PER_PASS = 8                  # tickets read per pass: one model call each (3 until 2 Dec 2026)
MAX_TOKENS = 3000                 # the parts take room
VERDICTS = ("whole", "split", "duplicate", "cannot")
KINDS = ("fix", "test", "docs", "chore", "research", "feature")
MAX_BODY = 7900                   # the broker takes a request's body up to 8000 characters
MAX_FORWARDED = 6                 # parts forwarded, with the count the model gave: the tick refuses more than policy allows
KEYS = {"verdict", "reason", "duplicate_of", "children"}
CHILD_KEYS = {"title", "what", "why", "done", "size", "paths", "kind", "after"}
LIMITS = {"title": (8, 70), "what": (20, 400), "why": (20, 500), "done": (10, 400)}
_KEY_RE = re.compile(r"(?:size|narrow|large)/[A-Za-z0-9._-]{1,100}/[0-9]{1,9}/[0-9]{8}T[0-9]{6}Z")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_PATH_RE = re.compile(r"[A-Za-z0-9._*?/+-]{1,200}")
FIELDS = ("kind", "repo", "issue", "title", "text", "depth", "max_children", "limits", "declared", "similar", "candidates", "findings", "high_risk")
TRIAL_KEYS = {"verdict", "reason"}
TRIAL_MAX_TOKENS = 600


def _path_ok(path) -> bool:
    if not isinstance(path, str) or not _PATH_RE.fullmatch(path):
        return False
    parts = path.split("/")
    return not path.startswith("/") and ".." not in parts and "" not in parts


def parse_answer(answer, strict_object, text_ok, entry: dict) -> tuple[dict | None, str]:
    """(the model's reading as the tick takes it, or None; why not). Strict:
    exactly {verdict, reason, duplicate_of, children}, each of its kind; each
    part exactly {title, what, why, done, size, paths, kind, after}. A
    duplicate only of a ticket the tick offered. More parts than may be
    forwarded are cut to MAX_FORWARDED, with the count kept: the tick
    refuses a split into more than policy allows, and says so."""
    data = strict_object(answer, KEYS)
    if data is None:
        return None, "its answer was not the one JSON object asked for"
    if data["verdict"] not in VERDICTS or (data["verdict"] == "cannot" and entry.get("kind") not in ("narrow", "large")):
        return None, "its answer named no verdict it may give"
    if not text_ok(data["reason"], 300, 1) or "\n" in data["reason"]:
        return None, "its reason was not one or two plain sentences"
    of, rows = data["duplicate_of"], data["children"]
    offered = {c.get("issue") for c in entry.get("candidates") or [] if isinstance(c, dict)}
    if isinstance(of, bool) or not isinstance(of, int) or (data["verdict"] == "duplicate") != bool(of) or (of and of not in offered):
        return None, "it named a duplicate the tick did not offer"
    if not isinstance(rows, list) or (data["verdict"] == "split") != bool(rows):
        return None, "its parts did not fit its verdict"
    children = []
    for row in rows[:MAX_FORWARDED]:
        if not isinstance(row, dict) or set(row) != CHILD_KEYS:
            return None, "a part was not of the shape asked for"
        if any(not text_ok(row[name], high, low) for name, (low, high) in LIMITS.items()) or "\n" in row["title"]:
            return None, "a part's words did not fit their limits"
        size, paths = row["size"], row["paths"]
        if (isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= 100000 or not isinstance(paths, list) or len(paths) > 10
                or not all(_path_ok(p) for p in paths) or len(set(paths)) != len(paths) or row["kind"] not in KINDS or not isinstance(row["after"], bool)):
            return None, "a part's size, paths, kind or order was not of the shape asked for"
        children.append({**{name: " ".join(row[name].split()) for name in LIMITS}, "size": size, "paths": paths, "kind": row["kind"],
                         "after": row["after"]})
    return {"verdict": data["verdict"], "reason": " ".join(data["reason"].split()), "duplicate_of": of, "children": children,
            "count": len(rows)}, ""


class Sizing:
    """The lead's pass over the tickets in its feed's `size_check`."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        """`helpers`: the lead's own `block`, `strict_object`, `text_ok`,
        `one_line`, `redact`, `utc` and `max_title`, so the two speak alike."""
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.size_prompt
        self._decided: set = set()
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        """The keys read before (the log), so a restart does not read a
        ticket twice. The tick answers a key once anyway."""
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "size" and isinstance(entry.get("key"), str):
                        self._decided.add(entry["key"])
        except (OSError, UnicodeDecodeError):
            return

    def waiting(self) -> list:
        """The tickets in the feed's `size_check` not read yet, each of its shape."""
        feed = self.lead.broker.feed() or {}
        out = []
        for entry in feed.get("size_check") or []:
            if (isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and entry["key"] not in self._decided
                    and isinstance(entry.get("repo"), str) and _REPO_RE.fullmatch(entry["repo"]) and isinstance(entry.get("title"), str)
                    and entry.get("kind") in ("size", "narrow", "large") and entry["key"].startswith(entry["kind"] + "/")):
                out.append(entry)
        return out

    def read(self, entry: dict) -> tuple[dict | None, str]:
        """One reading by the local model: (the answer, '') or (None, why)."""
        tag = secrets.token_hex(8)
        data = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("TICKET", self.h["redact"](data), tag) + "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user, max_tokens=MAX_TOKENS)
        if answer is None:
            return None, "the local model did not answer"
        return parse_answer(answer, self.h["strict_object"], self.h["text_ok"], entry)

    def trial_due(self, entry: dict, answer: dict | None) -> bool:
        """Does the trial reviewer read this plan? Only while the trial runs
        (its `until` date, UTC, included), and only a split or a high-risk
        ticket's plan."""
        settings = self.lead.settings
        if not getattr(settings, "trial_model", "") or answer is None:
            return False
        if time.strftime("%Y-%m-%d", time.gmtime(self.clock())) > settings.trial_until:
            return False
        return answer["verdict"] == "split" or entry.get("high_risk") is True

    def review(self, entry: dict, answer: dict) -> dict | None:
        """The trial reviewer's verdict on the plan: {model, verdict, reason},
        or None when it did not answer in the shape asked for."""
        tag = secrets.token_hex(8)
        ticket = json.dumps({k: entry.get(k) for k in FIELDS if k not in ("similar", "candidates")}, ensure_ascii=True)
        plan = json.dumps({k: answer[k] for k in ("verdict", "reason", "duplicate_of", "children")}, ensure_ascii=True)
        user = (self.h["block"]("TICKET", self.h["redact"](ticket), tag) + "\n" + self.h["block"]("PLAN", self.h["redact"](plan), tag)
                + "\nNow answer with the one JSON object.\n")
        said = self.lead.gateway.respond_with(self.lead.settings.trial_model, self.lead.size_review_prompt, user)
        data = self.h["strict_object"](said, TRIAL_KEYS) if said is not None else None
        if (data is None or data["verdict"] not in ("agree", "disagree") or not self.h["text_ok"](data["reason"], 300, 1)
                or "\n" in data["reason"]):
            return None
        return {"model": self.lead.settings.trial_model, "verdict": data["verdict"], "reason": " ".join(data["reason"].split())}

    def decide(self, entry: dict) -> str:
        """One ticket: its reading, and the request to the broker. What the
        broker said (`queued`, `known`, or why not)."""
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        answer, why = self.read(entry)
        trial = None
        if self.trial_due(entry, answer):
            trial = self.review(entry, answer)
            self.lead.log.say(event="size_trial", key=entry["key"], verdict=(trial or {}).get("verdict") or "none")
            if trial is not None:
                answer = {**answer, "trial": trial}
        if answer is None:
            decision, body = "unknown", one_line(f"The size check could not read this ticket: {why}.", 300)
        else:
            decision, body = answer["verdict"], json.dumps(answer, ensure_ascii=True, separators=(",", ":"))
            if len(body) > MAX_BODY and "trial" in answer:
                # The trial never costs the reading: past the broker's size, it goes without its verdict.
                body = json.dumps({k: v for k, v in answer.items() if k != "trial"}, ensure_ascii=True, separators=(",", ":"))
            if len(body) > MAX_BODY:
                decision, body = "unknown", "The size check could not read this ticket: its answer was too long to hand on."
        title = one_line(redact(f"Size check: {entry['title']}"), max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "size", "repo": entry["repo"], "title": title,
            "body": body, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_size", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "size", "key": entry["key"], "decision": decision,
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._decided.add(entry["key"])
            self.lead.log.append(event="size", time=utc(self.clock()), key=entry["key"], decision=decision, request_id=request["request_id"],
                                 parts=len((answer or {}).get("children") or []), trial=(trial or {}).get("verdict") or "")
        self.lead.log.say(event="size", result=taken, key=entry["key"], decision=decision)
        return taken

    def pass_once(self) -> int:
        """At most MAX_PER_PASS tickets; how many were read and handed on."""
        done = 0
        for entry in self.waiting()[:MAX_PER_PASS]:
            if self.decide(entry) in ("queued", "known"):
                done += 1
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 20.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="size", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
