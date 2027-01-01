"""A ticket the owner asked for, filed as soon as the lead leaves the request
(docs/lead.md, "Filed at once").

The tick used to be the only one to file it. A tick runs a full Plan (12 to
16 minutes on 2026-12-21), one at a time, and yields within four minutes of
the last, so "file a ticket for X" took from ten minutes to half an hour to
be answered. Filing needs none of what a Plan reads: only policy.yml's
`tracker_items`, where the company's tickets go, and how many were filed.

So the tick leaves that rule here each time it fetches the lead's requests
(`POST /v1/lead/ticket-rule`), and a request of kind `ticket` that the rule
lets through is filed at once, by the same create path and under the same
key (`lead/<request id>`) as the tick's own. The request still waits for the
tick, which decides it as before, writes its ledger line and sends the same
item: the tracker has that key already (`present`), so there is one ticket,
and the lead is told once.

This only ever files sooner what the tick would file. Everything else waits
for the tick, exactly as before:
  - a channel's proposal: its lane is triage's to pick;
  - a rule older than RULE_SECONDS, or none (the tick stopped, by its kill
    switch or otherwise, or this process just began);
  - a provenance the rule doesn't list, readings that split, a cap that is
    full, a review date that passed;
  - a tracker that did not take the item.
It never starts work, and puts on no label that would.

Log lines carry the business, the request's id and the result, never a word
of the ticket. Standard library only.
"""

from __future__ import annotations

import json
import re
import threading
import time

__all__ = ["TicketsNow", "parse_rule", "RULE_SECONDS", "MAX_RULE_BYTES"]

RULE_SECONDS = 3600.0       # ticks come about every ten minutes; past this the tick is taken to have stopped
MAX_RULE_BYTES = 32 * 1024
MAX_PEOPLE = 200
MAX_TEXT_CHARS = 8000       # scripts/agentlib/trackeritems.py MAX_TEXT_CHARS
_PROJECT_RE = re.compile(r"[A-Z0-9]{1,12}")
# Why a client did not make an item, when it surely did not: the place is not there, or the tracker answered no
# (broker.py `PlaneDesk.create`, linear.py `LinearDesk.create`). Anything else may be an answer that was lost.
_NOT_MADE_RE = re.compile(r"unknown_project|unknown_team|daily_cap|create_4[0-9]{2}")
_WORD_RE = re.compile(r"[a-z][a-z_]{0,39}")
_DATE_RE = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
_KEYS = {"schema", "tracker", "project", "provenance", "per_intake", "per_day", "review_by", "people"}


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 1000


def parse_rule(data) -> dict | None:
    """The tick's rule, or None when it is not one: `{"schema": 1,
    "tracker": ""}` (nothing is filed at once) or every field of `_KEYS`,
    each of its kind. `people` maps a name as the lead may say it (lower
    case) to that person's display name in the tracker."""
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None
    if data.get("tracker") == "" and set(data) == {"schema", "tracker"}:
        return {"tracker": ""}
    if set(data) != _KEYS or data["tracker"] not in ("plane", "linear"):
        return None
    provenance, people = data["provenance"], data["people"]
    if (not isinstance(data["project"], str) or not _PROJECT_RE.fullmatch(data["project"])
            or not isinstance(provenance, list) or len(provenance) > 20 or not all(isinstance(p, str) and _WORD_RE.fullmatch(p) for p in provenance)
            or not _count(data["per_intake"]) or not _count(data["per_day"])
            or not isinstance(data["review_by"], str) or not _DATE_RE.fullmatch(data["review_by"])
            or not isinstance(people, dict) or len(people) > MAX_PEOPLE
            or not all(isinstance(v, str) and 1 <= len(k) <= 120 and 1 <= len(v) <= 120 and "\n" not in v for k, v in people.items())):
        return None
    return {key: data[key] for key in _KEYS - {"schema"}}


class TicketsNow:
    """`queue`: the lead's (`LeadQueue`: it counts what was filed and holds
    the outcomes); `desks`: {"plane": desk, "linear": desk}, the broker's
    own clients; `parse_create`: its `parse_create_request`; `creates`: its
    allowance of created items."""

    def __init__(self, queue, desks: dict, parse_create, creates, log, clock=time.time):
        self.queue, self.desks, self.parse_create, self.creates = queue, dict(desks), parse_create, creates
        self.log, self.clock = log, clock
        self._lock = threading.Lock()
        self._rules: dict = {}

    def learn(self, business: str, rule: dict, now: float) -> None:
        with self._lock:
            self._rules[business] = (now, rule)

    def rule(self, business: str, now: float) -> dict | None:
        with self._lock:
            at, rule = self._rules.get(business, (0.0, None))
        return rule if rule is not None and rule["tracker"] and 0 <= now - at <= RULE_SECONDS else None

    def waits(self, business: str, request: dict, rule: dict | None, now: float) -> str:
        """Why this request is the tick's to file, or '' when it may go now
        by this rule (its counts are the queue's, as it reserves its place)."""
        if rule is None:
            return "no_rule"
        if request["source"]["provenance"] not in rule["provenance"]:
            return "provenance"
        if request["agreement"] != "agreed":
            return "readings_split"
        if time.strftime("%Y-%m-%d", time.gmtime(now)) > rule["review_by"]:
            return "review_by_passed"
        if business not in getattr(self.desks.get(rule["tracker"]), "sites", {}):
            return "no_tracker"
        return ""

    def take(self, business: str, request: dict) -> None:
        """File it on a thread of its own: the lead's request is answered
        without waiting for the tracker."""
        threading.Thread(target=self.file, args=(business, request), daemon=True, name="ticket-now").start()

    def file(self, business: str, request: dict) -> str:
        """One ticket request, filed now or left to the tick. What was done,
        for the log. Never raises: what fails here is filed by the tick."""
        request_id, now = request["request_id"], self.clock()
        rule = self.rule(business, now)      # read once: a new one that comes meanwhile is the next request's
        said = self.waits(business, request, rule, now) or self.queue.reserve_ticket(business, request_id, rule, now)
        if not said:
            try:
                said, ref = self._create(business, request, rule)
            except Exception as error:  # noqa: BLE001 - the tick files it, as it did before there was this
                # A client's own error (it has a `reason`) comes out of `create` only before the first item: in the loop it is that
                # item's result. So nothing was made. Any other error may have come after.
                reason = str(getattr(error, "reason", "") or "")
                said, ref = f"failed_{reason or type(error).__name__}"[:60], "" if reason else None
            if ref:
                named = request["assignee"] and not self._assignee(rule, request)
                self.queue.ticket_filed(business, request_id, ref, "tracker_items.no-owner" if named else "tracker_items", self.clock())
            elif ref is not None:
                self.queue.release_ticket(business, request_id)
        self.log(event="ticket_now", business=business, request_id=request_id, result=said)
        return said

    @staticmethod
    def _assignee(rule: dict, request: dict) -> str:
        return rule["people"].get(request["assignee"].strip().casefold(), "")

    def _create(self, business: str, request: dict, rule: dict) -> tuple[str, str]:
        """(result, ref), ref '' when it is surely not there and None when it may
        be (an answer that was lost): it keeps its place then, and the tick
        asks for it in the same project. The item exactly as the planner's `lead_ticket`
        writes it, for the tick sends the same one again."""
        text = (f"{request['body']}\n\nAsked by the owner: \"{request['source']['quote']}\"\n"
                f"Filed by the lead for the owner (request {request['request_id'][:8]}).")[:MAX_TEXT_CHARS]
        item = {"key": f"lead/{request['request_id']}", "project": rule["project"], "title": request["title"].strip(), "text": text, "labels": [],
                "assignee": self._assignee(rule, request), "link": None}
        shaped = self.parse_create(json.dumps({"items": [item]}).encode("ascii"))
        if not shaped:
            return "not_a_ticket", ""
        allowance, made = self.creates.take(business, 1), {}
        try:
            made = self.desks[rule["tracker"]].create(business, shaped, allowance)[0]
        finally:
            self.creates.give_back(business, allowance - (1 if made.get("result") == "created" else 0))
        ref = made.get("ref") if made.get("result") in ("created", "present") else None
        if isinstance(ref, str) and ref:
            return made["result"], ref
        return f"not_taken_{made.get('why') or made.get('result')}"[:60], "" if _NOT_MADE_RE.fullmatch(str(made.get("why") or "")) else None
