"""The lead's lane of triage (docs/lead.md, "Triage"): routine proposals,
decided by the lead.

The tick decides by code which proposals are routine (policy.yml's
`triage:`) and lists them in the status feed (`for_lead`), which the lead
reads from the broker's mirror. For each one not decided before, the lead
reads it twice, a local model and the frontier, each answering `accept`,
`decline` or `ask` with a reason. When the two differ, the frontier reads it
once more with both answers. Only what two of them say is the decision;
anything else goes to the coordinator, with why (`agentlib/triage.py`
`combine`, the same rule the tick knows). The decision
goes to the broker as a request of kind `triage`, which the tick checks
again by code and writes down before the tracker hears of it, as the lead's
own account. An accept puts the item in the backlog: it never starts work.

A decision the tick never wrote down comes back: the feed lists only what has
no Triage line yet, so a key still in `for_lead` RETRY_SECONDS after the lead
decided it was refused or lost on the way, and the same decision goes again
(its reason and its first time, never a new reading), its earlier request
taken back from the broker first so two never wait at once. And a
proposal the broker did not take goes behind the others next pass, the one
refused longest ago first, so a few it keeps refusing never hold the rest back.

The lead holds no credential for the tracker; it decides words, never a
lane: what it may decide at all is the tick's to say.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
import secrets
import threading
import time

import ordering
import passtime  # beside this file, here and in the image
from vectorasks import NOT_TAKEN

POLL_SECONDS = 300.0
# A pass reads until the list is empty (3 a pass until 2026-12-22, with 57 cards waiting). It ends early when this
# many in a row came to nothing, no answer from a model or none from the broker: then the rest wait for the next
# pass, so an outage neither spends a reading on each card nor hands them all to the coordinator unread.
GIVE_UP_AFTER = 3
# How often in a row a card is read with nothing to decide from before it rests for UNREAD_REST, and how many such rounds it
# gets, about a day, before it goes on as one the lead got no answer on. Until 2026-12-23 it went on after the first round:
# 29 cards did only because no model answered, most of them in two hours in which both plans were used up.
UNREAD_TRIES = 3
UNREAD_REST = 6 * 3600.0
UNREAD_ROUNDS = 4
# The log's line for each such try. Until 2026-12-23 the tries were only in memory: six Leads in one morning each began at
# one, so a card whose answer breaks off every time never got to its last try and cost a paid reading again and again.
NO_ANSWER = "triage_no_answer"
# How such an answer began until then (agentlib/triage.py UNREAD, the same words): it decided nothing, so the card is read again.
UNREAD = "The lead could not read this proposal twice"
# A key still in the feed's `for_lead` this long after the lead decided it is read again: its
# decision was never written down (a tick refused it, or it was lost). Until 2026-12-19 a key
# was read once for good: on 12-18 a tick with no Plane listing refused nine decisions, those
# items stayed the oldest twelve the feed lists, and the lead read none of the 75 on its lane.
RETRY_SECONDS = 2 * 3600.0
NO_READING = f"The lead got no usable answer on this in {UNREAD_TRIES * UNREAD_ROUNDS} tries over most of a day."
DECISIONS = ("accept", "decline", "ask")
# What VECTOR and the owner read of a decision VECTOR asked for (the tick writes it down next).
SAID = {"accept": "The Lead accepted it", "decline": "The Lead declined it", "ask": "The Lead couldn't decide it and passed it on"}
KEYS = {"decision", "reason", "question"}
# How sure the reading is, and what would make it surer: both or neither.
# A hint for the person who reads the reason, never a gate: `combine`
# does not see them (tests: `test_how_sure_never_decides`).
HINT_KEYS = frozenset({"sure", "would_raise"})
# What a no may name as its proof (docs/lead.md, "Done already, or a copy"): the ticket this copies, or the merged
# pull request that did it. The tick checks it by code before anything closes on it.
PROOF_KEYS = frozenset({"copy_of", "done_in"})
_COPY_RE = re.compile(r"[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_DONE_RE = re.compile(r"[A-Za-z0-9._-]{1,45}#[1-9][0-9]{0,8}")
# A ghost's proposal, or a tracker item on the lead's lane by its own id (`plane/<id>`; docs/lead.md, "The lead's lane").
_KEY_RE = re.compile(r"(?:ghost|schedule)/[A-Za-z0-9._/-]{1,200}|plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_REQUEST_RE = re.compile(r"[0-9a-f]{32}")
FIELDS = ("title", "kind", "repo", "size", "rule", "what", "why", "if_accepted", "if_declined", "risk", "asked_by", "wanted", "merged")


REASON = 300          # a reason as it is handed on (agentlib/triage.py MAX_REASON)
REASON_READ = 4000    # longer than this is not a reason


def shorten(text, text_ok, most: int = REASON) -> str | None:
    """An explanation as one line of at most `most` characters, cut between
    words; None when it is not text, is empty, holds control characters or
    runs past REASON_READ. For a reason alone, which only says why: until
    2026-12-17 a long one threw the whole answer away (11 size checks from
    Dec 1 to 16). Never for words that are acted on as written: a question,
    a title, a ruling, a definition of done."""
    line = " ".join(text.split()) if isinstance(text, str) else ""
    if not text_ok(line, REASON_READ, 1):
        return None
    return line if len(line) <= most else line[:most - 3].rsplit(" ", 1)[0].rstrip(" ,;:.") + "..."


def parse_decision(answer, strict_object, text_ok) -> dict | None:
    """One reading's answer, strictly: {decision, reason, question}, the
    reason one or two sentences, a question only with `ask`; and `sure`
    (0 to 100) and `would_raise` (one line), or None for both when the
    answer leaves them out or gives them in another shape. `proof`: what a
    no names (`proof_words`), or ''."""
    data = strict_object(answer, KEYS | HINT_KEYS | PROOF_KEYS, PROOF_KEYS) or strict_object(answer, KEYS | PROOF_KEYS, PROOF_KEYS)
    if data is None or data["decision"] not in DECISIONS:
        return None
    reason = shorten(data["reason"], text_ok)
    if reason is None or not text_ok(data["question"], 200) or "\n" in data["question"]:
        return None
    if data["decision"] == "ask" and not data["question"].strip().endswith("?"):
        return None
    if data["decision"] != "ask" and data["question"]:
        return None
    sure, raise_ = data.get("sure"), data.get("would_raise")
    if not (isinstance(sure, int) and not isinstance(sure, bool) and 0 <= sure <= 100 and text_ok(raise_, 200) and "\n" not in raise_):
        sure, raise_ = None, None
    return {"decision": data["decision"], "reason": reason, "question": " ".join(data["question"].split()),
            "sure": sure, "would_raise": " ".join(raise_.split()) if raise_ else None,
            "proof": proof_words(data.get("copy_of"), data.get("done_in")) if data["decision"] == "decline" else ""}


def proof_words(copy_of, done_in) -> str:
    """The fixed words in front of a no that names one proof, as the tick
    reads them (agentlib/leadproof.py), or '' for none, both, or another shape."""
    if isinstance(copy_of, str) and _COPY_RE.fullmatch(copy_of) and not done_in:
        return f"A copy of {copy_of}: "
    if isinstance(done_in, str) and _DONE_RE.fullmatch(done_in) and not copy_of:
        return f"Done already in {done_in}: "
    return ""


# A reason in the model's own words that starts like a proof: it may only repeat the ticket's text.
_LIKE_PROOF = re.compile(r"\s*(?:a copy of|done already in)\b", re.I)


def own_words(reason: str) -> str:
    """A model's reason that can't be read as a proof: those words are only ever this code's, from the answer's own fields."""
    return f"In the lead's words: {reason}" if _LIKE_PROOF.match(reason) else reason


def proof_of(local: dict | None, frontier: dict | None, third: dict | None = None) -> str:
    """The proof of the reading whose reason the no carries (`combine`),
    unless another reading that says no names a different one."""
    said = [r for r in (third, frontier, local) if r is not None and r["decision"] == "decline"]
    named = {r["proof"] for r in said if r["proof"]}
    return said[0]["proof"] if said and named == {said[0]["proof"]} else ""


def hint(local: dict | None, frontier: dict | None, decision: str, third: dict | None = None) -> str:
    """"N% sure; what would raise it: ..." of the reading whose words the
    decision carries (`combine`), or ''. Words for the reader only."""
    if local is None or frontier is None:
        return ""
    if decision == "ask":
        asked = [r for r in (third, frontier, local) if r is not None and r["decision"] == "ask"]
        reading = asked[0] if asked else None
    else:
        reading = third or frontier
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


def combine(local: dict | None, frontier: dict | None, third: dict | None = None) -> tuple[str, str]:
    """The lead's decision from its readings (each {decision, reason,
    question} or None): what both of the two say; when they differ, what the
    `third`, which saw both, says with one of them; else `ask`, with why.
    (decision, reason). The tick's code (`agentlib/triage.py`) is the same rule;
    this copy keeps the lead's image free of the engine."""
    if local is None or frontier is None:
        return "ask", "The lead could not read this proposal twice, so it is yours to decide."
    if local["decision"] == frontier["decision"]:
        return frontier["decision"], (f"The lead isn't sure: {frontier['question'] or frontier['reason']}" if frontier["decision"] == "ask" else frontier["reason"])
    if third is not None and third["decision"] in ("accept", "decline") and third["decision"] in (local["decision"], frontier["decision"]):
        return third["decision"], third["reason"]
    asked = next((r for r in (third, frontier, local) if r is not None and r["decision"] == "ask"), None)
    if asked is not None:
        return "ask", f"The lead isn't sure: {asked['question'] or asked['reason']}"
    return "ask", "The lead isn't sure: its readings disagree on this one."


def text_of(entry: dict) -> str:
    """A digest of what the lead reads of a proposal: an edited one has another."""
    return hashlib.sha256(json.dumps({k: entry.get(k) for k in FIELDS}, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()[:16]


def _seconds(stamp) -> float:
    """A log line's `time` (YYYY-MM-DDTHH:MM:SSZ) in seconds, or 0.0."""
    try:
        return calendar.timegm(time.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError, OverflowError):
        return 0.0


class Triage:
    """The lead's pass over the routine proposals in its feed."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        """`helpers`: the lead's own `block`, `strict_object`, `text_ok`,
        `one_line`, `redact`, `utc` and `max_title`, so the two speak alike."""
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.triage_prompt
        # Each key the lead decided, as its log keeps it: {at (seconds, for the retry's window),
        # request_id, decision, body, decided_at}. And when the broker last did not take each key
        # (a count that only grows, so the one refused longest ago goes first).
        self._decided: dict = {}
        self._not_taken: dict = {}
        self._refusals = 0
        # How often in a row a model did not answer about each key (kept in the log too, `NO_ANSWER`).
        self._unread: dict = {}
        # When each of those is read again, after a round of UNREAD_TRIES.
        self._rests: dict = {}
        # The plans are used up: no card is read before this time (`read`, Gateway.plan_wait).
        self._plan_due = 0.0
        # Set by an order about this round (ordering.py): it starts now.
        self.nudge = threading.Event()
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        """What the lead decided before (its log), the last line of each key
        by the order written, so a restart neither reads a proposal twice
        within RETRY_SECONDS nor loses which request was its latest. A line
        whose time cannot be read counts as long ago, and so does one ahead
        of the clock."""
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == NO_ANSWER and isinstance(entry.get("key"), str):
                        tries = entry.get("tries")
                        if type(tries) is int and 0 < tries < UNREAD_TRIES * UNREAD_ROUNDS:
                            self._unread[entry["key"]] = tries
                            # A time ahead of the clock counts as now: it rests no longer than a round's rest.
                            self._rests[entry["key"]] = min(_seconds(entry.get("time")), self.clock()) + UNREAD_REST if tries % UNREAD_TRIES == 0 else 0.0
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "triage" and isinstance(entry.get("key"), str):
                        self._unread.pop(entry["key"], None)
                        self._rests.pop(entry["key"], None)
                        if str(entry.get("body") or "").startswith(UNREAD):
                            self._decided.pop(entry["key"], None)       # no model answered: nothing was decided
                            continue
                        made, decision = entry.get("request_id"), entry.get("decision")
                        at = _seconds(entry.get("time"))
                        # A time ahead of the clock counts as long ago: a retry is safe (the same decision, the
                        # earlier request taken back first), and a restart never pushes it further out.
                        at = at if at <= self.clock() else 0.0
                        first = entry.get("decided_at") if isinstance(entry.get("decided_at"), str) and 0.0 < _seconds(entry.get("decided_at")) <= self.clock() else ""
                        self._decided[entry["key"]] = {
                            "at": at,
                            "request_id": made if isinstance(made, str) and _REQUEST_RE.fullmatch(made) else "",
                            "decision": decision if decision in DECISIONS else "",
                            "body": entry.get("body") if isinstance(entry.get("body"), str) else "",
                            "text": entry.get("text") if isinstance(entry.get("text"), str) else "",
                            # A line from before `decided_at` was kept: its own time, fixed here, so a failed
                            # take-back (which moves `at`) never makes the decision look newer.
                            "decided_at": first or (self.h["utc"](at) if at > 0.0 else "")}
        except (OSError, UnicodeDecodeError):
            return

    def earlier(self, entry: dict) -> dict | None:
        """What the lead decided on this key before, if that still answers
        the question: not once the item was tried again and dropped since
        (`since`, the tick's: planner `triage_queue`)."""
        found = self._decided.get(entry["key"])
        since = _seconds(entry.get("since"))
        return found if found is None or _seconds(found.get("decided_at")) > since or since <= 0.0 else None

    def waiting(self) -> list:
        """The proposals in the feed's `for_lead` not decided yet, or decided
        RETRY_SECONDS ago and listed still, each of its shape; what VECTOR
        asked for first (vectorasks.py), those the broker did not take last
        after the rest."""
        feed = self.lead.broker.feed() or {}
        now = self.clock()
        out = []
        for entry in self.lead.asks.first([e for e in feed.get("for_lead") or [] if isinstance(e, dict)]):
            if (isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"])
                    and now >= self._rests.get(entry["key"], 0.0)
                    and (entry.get("ask") or now - (self.earlier(entry) or {"at": now - RETRY_SECONDS - 1})["at"] >= RETRY_SECONDS)
                    and isinstance(entry.get("repo"), str) and _REPO_RE.fullmatch(entry["repo"]) and isinstance(entry.get("title"), str)):
                out.append(entry)
        return sorted(out, key=lambda entry: (not entry.get("ask"), self._not_taken.get(entry["key"], 0)))

    def take_back(self, key: str) -> bool:
        """Before a decision is sent again: its earlier request taken back
        from the broker's waiting list, so two of it never wait at once (one
        may only have waited, for a tick with Plane's whole list or for the
        day's room). False when the broker did not answer: then nothing is
        sent yet, and it is tried again after RETRY_SECONDS."""
        made = self._decided[key]["request_id"]
        if not made or self.lead.broker.withdraw([made]):
            return True
        self._decided[key]["at"] = self.clock()
        self.lead.log.say(event="triage", result="not_taken_back", key=key)
        return False
    def read(self, entry: dict) -> tuple:
        """The two readings of one proposal, each None if it could not be had,
        and a third only when those two differ (else None)."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        tag = secrets.token_hex(8)
        data = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("PROPOSAL", data, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}
        prompt = self.prompt + self.lead.orders.section("waiting-cards")

        def local():
            answer = self.lead.gateway.chat(self.lead.settings.local_model, prompt, user, seconds=passtime.lab_seconds(self.lead.settings))
            found["local"] = (parse_decision(answer, strict_object, text_ok) if answer is not None else None, self.lead.gateway.chat_answered())

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        if self.lead.gateway.next_is_paid("triage"):
            # The other reading costs by the answer: the lab's, which is free, comes first, and without it no other is bought. On
            # 2026-12-23 20 of 125 paid readings went to cards the lab's model had not answered, or were read again for it.
            thread.join(passtime.lab_seconds(self.lead.settings) + 5)
            if found.get("local", (None, ""))[0] is None:
                self._plan_due = 0.0
                return None, None, None
        answer = self.lead.gateway.respond(self.lead.ruled(prompt), user, purpose="triage")
        frontier = parse_decision(answer, strict_object, text_ok) if answer is not None else None
        thread.join(passtime.lab_seconds(self.lead.settings) + 5)
        first, by = found.get("local", (None, ""))
        if not self.lead.gateway.second_reading(by):
            # An answer from the local reading's family is one reading, not two (docs/lead.md, "One reading is not two"): not had.
            frontier = None
        third = None
        if first is not None and frontier is not None and first["decision"] != frontier["decision"]:
            # They differ: one more reading of the whole item, with what both said. 10 of the 39 items the
            # lead sent to the coordinator on 2026-12-17 were only this.
            said = json.dumps([{k: r[k] for k in ("decision", "reason", "question")} for r in (first, frontier)], ensure_ascii=True)
            answer = self.lead.gateway.respond(self.lead.ruled(prompt), self.h["block"]("PROPOSAL", data, tag) + self.h["block"]("TWO READINGS", said, tag)
                                               + "\nTwo readings of it differ. Weigh both against the proposal itself and decide. Answer with the one JSON object.\n",
                                               purpose="triage", past_share=True)
            third = parse_decision(answer, strict_object, text_ok) if answer is not None and self.lead.gateway.second_reading(by) else None
        # No reading of another family because the plans are used up: every card waits for one (`decide`). A model that
        # can still be asked and broke off holds up this card alone, which is read again as `unread`: on 2026-12-23 one
        # broken answer of the paid model, asked because the plans were spent, made every card wait 25 minutes.
        broke = not self.lead.gateway.second_reading(by) and self.lead.gateway.broke()
        if broke:
            frontier = third = None
        wait = None if broke or self.lead.gateway.second_reading(by) else self.lead.gateway.plan_wait(purpose="triage")
        self._plan_due = 0.0 if wait is None else self.clock() + wait
        return first, frontier, third

    def decide(self, entry: dict) -> str:
        """One proposal: its two readings, the decision, the request to the
        broker. What the broker said (`queued`, `known`, or why not;
        `not_taken_back` when an earlier request of it could not be;
        `unread` when there were no two readings to decide from: nothing is
        sent, and it is read again next pass behind the others, after
        UNREAD_TRIES of them UNREAD_REST later, UNREAD_ROUNDS times in all;
        `plan_wait` when no model of another family could read it because the
        plans are used up: nothing is sent and no try is counted, so a used-up
        plan never makes a card the coordinator's. No other card is read
        until a plan may be back, half an hour later at most).

        A key decided before (`again`) is not read again: the same decision
        goes again, with its reason and its first `decided_at`, under a new
        request id once the earlier request is taken back. So a request a
        tick took just before the take-back and records after it says the
        same, and the tick's day's wait for Plane's whole list
        (TRIAGE_LIST_WAIT_HOURS) counts from the first decision. A line from
        before the reason was kept goes with its decision and words saying so.

        One VECTOR asked about whose words changed since is read again, and
        one decided less than RETRY_SECONDS ago on the same words is not sent
        twice: the tick has it."""
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        earlier = self.earlier(entry)
        again = earlier is not None and earlier["decision"] in DECISIONS
        if entry.get("ask") and again:
            if earlier.get("text") != text_of(entry):
                again = False
            elif self.clock() - earlier["at"] < RETRY_SECONDS:
                return "known"
        if earlier is not None and not self.take_back(entry["key"]):
            # Any earlier request is taken back first, even one whose decision the log lost (then read anew).
            return "not_taken_back"
        if earlier is not None and not again:
            # Read anew: what was decided of the words of before is never sent again, whatever the broker says to this one.
            # Its log says so too (a line with no time and no decision), or a restart would bring the old one back.
            self._decided.pop(entry["key"])
            self.lead.log.append(event="triage", key=entry["key"], decision="forgotten", request_id="", body="", text="")
        local = frontier = third = None
        if again:
            decision = earlier["decision"]
            reason = earlier["body"] or f"The lead decided this before ({decision}); its reason was not kept."
            decided_at = earlier["decided_at"] or utc(earlier["at"] or self.clock())
        else:
            if self.clock() < self._plan_due:
                return "plan_wait"
            if self.lead.gateway.wait_why("triage") == "day_share" and not self.lead.gateway.other_family_has_room("triage"):
                # Known before anything is asked, the lab's model included: today's share of the paid model is used up.
                self._plan_due = self.clock() + (self.lead.gateway.plan_wait(purpose="triage") or 0.0)
                self.lead.log.say(event="triage", result="plan_wait", key=entry["key"], why="day_share", again=utc(self._plan_due))
                return "plan_wait"
            local, frontier, third = self.read(entry)
            if self._plan_due:
                self._refusals += 1
                self._not_taken[entry["key"]] = self._refusals
                self.lead.log.say(event="triage", result="plan_wait", key=entry["key"], why=self.lead.gateway.wait_why("triage"), again=utc(self._plan_due))
                return "plan_wait"
            unread = local is None or frontier is None
            tries = self._unread.get(entry["key"], 0) + 1 if unread else 0
            if 0 < tries < UNREAD_TRIES * UNREAD_ROUNDS:
                self._unread[entry["key"]] = tries
                if tries % UNREAD_TRIES == 0:
                    self._rests[entry["key"]] = self.clock() + UNREAD_REST
                self._refusals += 1
                self._not_taken[entry["key"]] = self._refusals
                self.lead.log.append(event=NO_ANSWER, time=utc(self.clock()), key=entry["key"], tries=tries)
                self.lead.log.say(event="triage", result="unread", key=entry["key"], tries=tries)
                return "unread"
            self._unread.pop(entry["key"], None)
            self._rests.pop(entry["key"], None)
            decision, reason = ("ask", NO_READING) if unread else combine(local, frontier, third)
            proof = proof_of(local, frontier, third) if decision == "decline" else ""
            reason = proof + (one_line(redact(with_hint(reason if proof else own_words(reason), hint(local, frontier, decision, third), 300 - len(proof))), 300 - len(proof))
                              or "No reason given.")
            decided_at = utc(self.clock())
        title = one_line(redact(entry["title"]), max_title)
        if len(title) < 8:
            title = one_line(f"Proposal: {title}", max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "triage", "repo": entry["repo"], "title": title,
            "body": reason, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_triage", "quote": title[:500]},
            "agreement": "agreed", "decided_at": decided_at, "target": "triage", "key": entry["key"], "decision": decision,
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._decided[entry["key"]] = {"at": self.clock(), "request_id": request["request_id"], "decision": decision, "body": reason,
                                           "text": text_of(entry), "decided_at": decided_at}
            self._not_taken.pop(entry["key"], None)
            self.lead.log.append(event="triage", time=utc(self.clock()), key=entry["key"], decision=decision, request_id=request["request_id"],
                                 body=reason, text=text_of(entry), decided_at=decided_at, **({"again": True} if again else {}),
                                 local=(local or {}).get("decision"), frontier=(frontier or {}).get("decision"), **({"third": third["decision"]} if third else {}))
        else:
            self._refusals += 1
            self._not_taken[entry["key"]] = self._refusals
        self.lead.log.say(event="triage", result=taken, key=entry["key"], decision=decision, **({"again": True} if again else {}))
        return taken

    def pass_once(self, stop: threading.Event | None = None) -> int:
        """Every proposal that waits, in the feed's order, until none is left
        (GIVE_UP_AFTER in a row that came to nothing end the pass); how many
        were decided. A card that waits for a plan is no failure, and what
        was decided before needs no reading and still goes."""
        done = failed = 0
        if self.lead.gateway.look_again():
            self._plan_due = 0.0        # a plan is back before its time: no card waits out the half hour
        for entry in self.waiting():
            if failed >= GIVE_UP_AFTER or stop is not None and stop.is_set():
                break
            taken = self.decide(entry)
            if taken in ("queued", "known"):
                done, failed = done + 1, 0
            elif taken != "plan_wait":
                failed += 1
            if entry.get("ask") and taken not in ("not_taken_back", "unread", "plan_wait"):      # those are read again on a later pass
                said = self._decided.get(entry["key"]) or {}
                if taken in ("queued", "known"):
                    self.lead.asks.answer(entry["ask"], "done", f"{SAID[said['decision']]}: {said['body']}")
                else:
                    self.lead.asks.answer(entry["ask"], "refused", NOT_TAKEN)
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 30.0
        while not ordering.rest(stop, self.nudge, delay):
            try:
                self.pass_once(stop)
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="triage", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
