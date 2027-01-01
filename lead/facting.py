"""The lead reads what a ticket is worth: its goal, its impact on it, its size,
a date and what it waits on (docs/lead.md, "The facts on a ticket").

The tick lists open tracker items whose facts are missing, or whose text
changed, in the status feed (`for_facts`). The lead's local model reads each
one twice, in separate calls with different questions and the goals in another
order; where the two differ, the lower one counts (`settle`). One answer goes
to the broker as a request of kind `words`, decision `facts`, and the tick
checks it by code (scripts/agentlib/ticketfacts.py) before anything is
written. Only the lab's own model reads here: never a plan, never a paid key,
so an answer that cannot be read is tried again later and never bought.

The lead remembers, from its log, what it read for each item. It reads an item
again only when its words (or the goals') changed and its labels are still the
ones it gave: a person's change stays.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import passtime  # beside this file, here and in the image

POLL_SECONDS = 300.0
RESEND_SECONDS = 3600.0           # listed again this long after a send: it never arrived, or was refused
MAX_SENDS = 3                     # tries for one version of an item, in all
# The lab's model is shared (the models builder, 2026-12-17: 2.5 times the load of three days before, answers slower). So:
CALL_GAP_SECONDS = 20.0           # one call at a time, and at most one start every 20 s
HOURS = (23, 7)                   # only from 23:00 to 07:00 Pacific
ZONE = ZoneInfo("America/Los_Angeles")
MAX_WAITING = 2                   # paused while vLLM has this many requests waiting (vllm:num_requests_waiting) ...
MAX_TTFT_SECONDS = 5.0            # ... or its time to first token is over this (the median of the last 5 minutes)
TAGS = ("ticket-facts",)          # the gateway's metadata.tags on every call, and logged (no `no-log`)
KEYS = {"goal", "quote", "impact", "size", "due", "due_quote", "waits"}
IMPACTS = ("little", "some", "big")                  # lowest first
SIZES = ("S", "M", "L")
MIN_QUOTE = 12
_KEY_RE = re.compile(r"plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_GOAL_RE = re.compile(r"[OG][1-9][0-9]?")
_REF_RE = re.compile(r"[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_DAY_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")


def _plain(text) -> str:
    return " ".join(str(text or "").translate({0x2018: "'", 0x2019: "'", 0x201c: '"', 0x201d: '"', 0x2013: "-", 0x2014: "-", 0x00a0: " "}).split()).casefold()


def parse_reading(answer, strict_object, goals: dict, entry: dict) -> dict | None:
    """(A given goal, `entry["goal"]`, is the only one a reading may name.)"""
    given = entry.get("goal") or ""
    reading = _parse_reading(answer, strict_object, goals, entry)
    if reading is None or (given and reading["goal"] != given):
        return None
    return reading


def _parse_reading(answer, strict_object, goals: dict, entry: dict) -> dict | None:
    """One reading, strictly, against the item it read; None if not one. A
    date or a ticket it waits on that is not well formed is left out."""
    data = strict_object(answer, KEYS) if answer is not None else None
    if data is None or not isinstance(data["goal"], str) or data["size"] not in SIZES or not isinstance(data["waits"], list):
        return None
    goal = data["goal"].strip()
    if goal not in ("upkeep", "none") and not (_GOAL_RE.fullmatch(goal) and goal in goals):
        return None
    if goal != "none" and data["impact"] not in IMPACTS:
        return None
    text = _plain(f"{entry.get('title') or ''} {entry.get('text') or ''}")
    quote = " ".join(str(data["quote"] or "").split())[:300]
    if goal not in ("upkeep", "none") and not entry.get("goal") and (len(_plain(quote)) < MIN_QUOTE or _plain(quote) not in text):
        return None
    if entry.get("goal") and _plain(quote) not in text:
        quote = ""
    due, due_quote = data["due"], " ".join(str(data["due_quote"] or "").split())[:300]
    if not (isinstance(due, str) and _DAY_RE.fullmatch(due) and due_quote and _plain(due_quote) in text):
        due, due_quote = "", ""
    return {"goal": goal, "quote": quote if goal not in ("upkeep", "none") else "", "impact": data["impact"] if goal != "none" else "", "size": data["size"],
            "due": due, "due_quote": due_quote, "waits": [ref for ref in data["waits"] if isinstance(ref, str) and _REF_RE.fullmatch(ref)][:5]}


def settle(one: dict, two: dict) -> dict:
    """One answer of two readings; where they differ, the lower counts: the
    smaller impact, with the goal of the reading that gave it, and the larger
    size. Only both together make a ticket serve no goal: where one of them
    does, it keeps the other's goal at little. A date and a blocker count only
    when both say them."""
    impact = min(one["impact"] or "little", two["impact"] or "little", key=IMPACTS.index)
    if one["goal"] == two["goal"]:
        held = one
    elif "none" in (one["goal"], two["goal"]):
        held = two if one["goal"] == "none" else one
    elif one["impact"] != two["impact"]:
        held = min(one, two, key=lambda r: IMPACTS.index(r["impact"]))
    else:
        held = two if two["goal"] == "upkeep" else one
    same_day = one["due"] and one["due"] == two["due"]
    return {"goal": held["goal"], "quote": held["quote"], "impact": "" if held["goal"] == "none" else impact, "size": max(one["size"], two["size"], key=SIZES.index),
            "due": one["due"] if same_day else "", "due_quote": one["due_quote"] if same_day else "", "waits": [ref for ref in one["waits"] if ref in two["waits"]]}


def labels_of(facts: dict) -> list:
    return sorted([f"goal:{facts['goal']}", f"size:{facts['size']}"] + ([f"impact:{facts['impact']}"] if facts["impact"] else []))


def complete(was: list) -> bool:
    kinds = {label.partition(":")[0].casefold() for label in was}
    return {"goal", "size"} <= kinds and ("impact" in kinds or "goal:none" in was)


def given(was: list, labels: list) -> list:
    """The labels the item will have: over a whole set of facts all of them
    are the new ones; else what somebody gave it stays (the tick's rule,
    ticketfacts.py `added`)."""
    held = [] if complete(was) else list(was)
    kinds = {label.partition(":")[0].casefold() for label in held}
    return sorted(held + [label for label in labels if label.partition(":")[0] not in kinds])


class _Paused(Exception):
    """The reading stops for now: outside its hours, or the model is busy."""


def pause_word(why: str) -> str:
    """The log's fixed word for why the reading paused (`hold`, `busy`)."""
    for start, word in (("only from", "hours"), ("no load check", "no_load_check"), ("the load check", "load_unanswered"),
                        ("its first token", "slow")):
        if why.startswith(start):
            return word
    return "queue" if why.endswith("requests wait at the lab's model") else "other"


def _seconds(value) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def in_hours(moment: datetime) -> bool:
    """Outside 07:00 to 23:00 Pacific."""
    hour = moment.astimezone(ZONE).hour
    return hour >= HOURS[0] or hour < HOURS[1]


def _query(base: str, expr: str, opener) -> float | None:
    """One instant Prometheus query's single number, or None."""
    url = f"{base}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    try:
        with opener(urllib.request.Request(url, headers={"Accept": "application/json"}), 10) as response:
            data = json.loads(response.read(65536).decode("utf-8"))
        result = data["data"]["result"]
        return float(result[0]["value"][1]) if result else 0.0
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def busy(load: tuple, opener=None) -> str:
    """Why the lab's model is too busy for the facts reading now, or ''. No
    load check configured, or no answer from it, is busy: never read blind."""
    if not load:
        return "no load check is configured (facts_load)"
    opener = opener or (lambda request, seconds: urllib.request.urlopen(request, timeout=seconds))  # noqa: S310 - the settings' address
    base, selector = load
    waiting = _query(base, f"sum(vllm:num_requests_waiting{selector})", opener)
    ttft = _query(base, f"histogram_quantile(0.5, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{selector}[5m])))", opener)
    if waiting is None or ttft is None:
        return "the load check did not answer"
    if waiting >= MAX_WAITING:
        return f"{int(waiting)} requests wait at the lab's model"
    if ttft == ttft and ttft > MAX_TTFT_SECONDS:     # NaN (no traffic) is not slow
        return f"its first token takes {ttft:.1f} s"
    return ""


class Facting:
    """The lead's pass over the items whose facts it reads."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.sleep = helpers.get("sleep", time.sleep)
        self.opener = helpers.get("opener")
        self.passes = passtime.PassTime(lead.log, "facts")
        self._last_start = 0.0
        self._read: dict = {}             # key: [fingerprint, tries, when, the labels given]
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        said = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(said, dict) and said.get("event") == "facts" and isinstance(said.get("key"), str) and isinstance(said.get("read"), str):
                        self._tried(said["key"], said["read"], _seconds(said.get("time")), said.get("labels") or [])
        except (OSError, UnicodeDecodeError):
            pass

    def _tried(self, key: str, read: str, at: float, labels: list) -> None:
        held = self._read.get(key)
        tries = held[1] + 1 if held is not None and held[0] == read else 1
        self._read[key] = [read, tries, at, sorted(labels) or (held[3] if held else [])]

    def due(self, entry: dict) -> bool:
        was, held = sorted(entry["was"]), self._read.get(entry["key"])
        if held is None:
            return not complete(was)          # a whole set of facts somebody gave it stays
        if held[0] == entry["read"]:
            return not complete(was) and held[1] < MAX_SENDS and self.clock() - held[2] >= RESEND_SECONDS
        return not was or was == held[3]      # new words, and the labels are still ours (or none)

    def goals(self) -> dict:
        block = (self.lead.broker.feed() or {}).get("goals")
        items = block.get("items") if isinstance(block, dict) else None
        return {i["id"]: str(i.get("text") or "")[:300] for i in items or [] if isinstance(i, dict) and _GOAL_RE.fullmatch(str(i.get("id") or ""))}

    def waiting(self) -> list:
        feed = self.lead.broker.feed() or {}
        return [e for e in feed.get("for_facts") or []
                if isinstance(e, dict) and isinstance(e.get("key"), str) and _KEY_RE.fullmatch(e["key"]) and isinstance(e.get("title"), str)
                and isinstance(e.get("read"), str) and isinstance(e.get("was"), list) and isinstance(e.get("goal", ""), str) and all(isinstance(x, str) for x in e["was"]) and self.due(e)]

    def read(self, entry: dict, goals: dict) -> dict | None:
        """Both readings settled, or None when either cannot be read."""
        found = []
        for prompt, listed in ((self.lead.facts_prompt, list(goals)), (self.lead.facts_second_prompt, list(reversed(goals)))):
            given = entry.get("goal") or ""
            fixed = (f"\nThis ticket's goal is already given: {given}. Use exactly that goal, and judge the impact on it.\n" if given else "")
            system = prompt.replace("@GOALS@", "\n".join(f"- {goal}: {goals[goal]}" for goal in listed) + fixed)
            data = json.dumps({"title": entry["title"], "text": str(entry.get("text") or "")}, ensure_ascii=True)
            user = self.h["block"]("TICKET", data, secrets.token_hex(8)) + "\nNow answer with the one JSON object.\n"
            why = self.hold()
            if why:
                raise _Paused(why)
            self._last_start = self.clock()
            answer = self.lead.gateway.chat(self.lead.settings.local_model, system, user, caller=TAGS[0], tags=TAGS, seconds=passtime.lab_seconds(self.lead.settings))
            reading = parse_reading(answer, self.h["strict_object"], goals, entry)
            if reading is None:
                return None
            found.append(reading)
        return settle(*found)

    def hold(self) -> str:
        """Before each call: outside its hours or the model busy, why ('' to
        go on); else wait out the gap since the last call's start."""
        if not in_hours(datetime.fromtimestamp(self.clock(), timezone.utc)):
            return "only from 23:00 to 07:00 Pacific"
        gap = self._last_start + CALL_GAP_SECONDS - self.clock()
        if gap > 0:
            self.sleep(gap)
        return busy(self.lead.settings.facts_load, self.opener)

    def send(self, entry: dict, goals: dict) -> str:
        one_line, redact, utc = self.h["one_line"], self.h["redact"], self.h["utc"]
        try:
            facts = self.read(entry, goals)
        except _Paused as paused:
            self.lead.log.say(event="facts", result="paused", key=entry["key"], reason=pause_word(paused.args[0] if paused.args else ""))
            return "paused"
        now = self.clock()
        if facts is None:
            taken, labels, request_id = "unreadable", [], ""
        else:
            labels, title = given(entry["was"], labels_of(facts)), one_line(redact(f"What {entry.get('ref') or 'an item'} is worth: {entry['title']}"), self.h["max_title"])
            request = {"request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "words", "repo": "", "title": title,
                       "body": json.dumps({**facts, "read": entry["read"], "was": sorted(entry["was"])}, ensure_ascii=True), "paths": [], "size": 1,
                       "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_words", "quote": title[:500]},
                       "agreement": "agreed", "decided_at": utc(now), "target": "words", "key": entry["key"], "decision": "facts"}
            request_id = request["request_id"]
            taken = self.lead.broker.leave(request)
        if taken in ("queued", "known", "unreadable"):
            self._tried(entry["key"], entry["read"], now, labels)
            self.lead.log.append(event="facts", time=utc(now), key=entry["key"], read=entry["read"], labels=labels, request_id=request_id)
        self.lead.log.say(event="facts", result=taken, key=entry["key"])
        return taken

    def pass_once(self) -> int:
        goals = self.goals()
        # As many as fit in the pass (passtime.py). `paused`, the hours or the load, ends it: the rest wait for the next.
        self.passes.each(self.waiting() if goals else [], lambda entry: self.send(entry, goals))
        return self.passes.moved

    def run(self, stop: threading.Event) -> None:
        delay = 75.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = self.passes.wait(POLL_SECONDS)
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="facts", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
