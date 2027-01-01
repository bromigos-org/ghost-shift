"""The lead's building pass (docs/lead.md, "Starting builders"; docs/sessions.md,
"VECTOR's builders").

Cards waited on "a builder" until the coordinator's chat on the owner's
workstation started one. Now the lead asks the session store for a builder
for each card on the builder lane that has none (`GET /v1/builders/due`, then
`POST /v1/builders`, op `start`), and, when a builder's pull request is open,
asks once that it goes into review and the merge queue (op `queue_pr`). The
builder host (bromigOS `bromigos builders host`) carries both out. The store
lists and takes only cards provably the builders' owner's or the system's own
(docs/sessions.md, "Whose builders"), and refuses a founders' card, a reserved matter, a second builder on a card and
more than its caps; this pass also keeps to PER_PASS starts a pass and fewer
than MAX_OPEN builders open.

No model is asked and no words are sent: the cards are the Command Center's own
(mover `builder`), and the store writes the brief itself, with the card's title
as data, so no one's message can reach a builder through the lead. Each ask's
key is the card and the day (a start) or the pull request (a queue), so a
retry or a restart is the same ask, and a card whose builder failed is asked
for again the next day, not in a loop.

Each pass also says why cards wait (`report`, and one log line `result=report`):
how many the store found eligible, how many were held and why (the store's own
reasons for a card it did not list, such as a tracker item no one can show the
owner or the system filed; the pass's capacity and per-pass limits; and each
refusal of a start, an approval hold among them), and how many builders it
started. Reporting changes nothing of what is asked.
"""

from __future__ import annotations

import re
import threading
import time

POLL_SECONDS = 300.0
PER_PASS = 2                   # starts asked in one pass
MAX_OPEN = 3                   # no start while this many builders are open
_CARD_RE = re.compile(r"(?:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}|GS-[1-9][0-9]{0,8})")
_PR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}")


# What the store's refusal of a start means for the report (sessions/sessions.py `builder_ask`, `_builder_card`):
# 403 `reserved` is an approval hold (the founders decide it, or it waits in the intake for an owner to accept),
# 429 `too_many` the store's own caps, 409 `already` a builder open on it, 403 `not_the_owners_card` a card not
# provably the owner's or the system's. A 202 `duplicate` was asked already today.
REFUSED_AS = {"reserved": "approval", "too_many": "capacity", "already": "builder_open", "not_the_owners_card": "not_provable",
              "duplicate": "asked_today"}
_REASON_RE = re.compile(r"[a-z][a-z_]{0,39}")
MAX_REASONS = 24


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _hold(held: dict, reason: str) -> None:
    if reason in held or len(held) < MAX_REASONS:
        held[reason] = held.get(reason, 0) + 1


def _store_held(value) -> dict:
    """The store's counts of builder-lane cards it did not list, by reason (`GET /v1/builders/due`, `held`);
    a reason out of shape or a count that is not one is left out."""
    held = {}
    for reason, count in (value.items() if isinstance(value, dict) else ()):
        if isinstance(reason, str) and _REASON_RE.fullmatch(reason) and _count(count) and len(held) < MAX_REASONS:
            held[reason] = count
    return held


def _why_refused(status: int, result) -> str:
    """The hold reason for a start the store did not queue: its code, as REFUSED_AS names it."""
    code = result if isinstance(result, str) and _REASON_RE.fullmatch(result) else "refused"
    return REFUSED_AS.get(code, code if status != 202 else "asked_" + code)


class Building:
    """The lead's pass over the builder lane."""

    def __init__(self, lead, store, clock=time.time):
        self.lead, self.store, self.clock = lead, store, clock
        self.report: dict = {}     # the last pass's: eligible, held by reason, started, open

    @property
    def enabled(self) -> bool:
        settings = self.lead.settings
        return bool(settings.sessions_url) and getattr(settings, "builders", True)

    def _day(self) -> str:
        return time.strftime("%Y%m%d", time.gmtime(self.clock()))

    def pass_once(self) -> dict:
        """One pass: {started, queued, refused} (counts), or {} when the store did not answer.
        What the pass made of the builder lane is `self.report` and one log line (`report`)."""
        status, due = self.store("GET", "/v1/builders/due")
        if status != 200 or not isinstance(due, dict):
            self.lead.log.say(event="building", result="unread", status=status)
            return {}
        out = {"started": 0, "queued": 0, "refused": 0}
        open_now = due.get("open") if isinstance(due.get("open"), int) and not isinstance(due.get("open"), bool) else MAX_OPEN
        start = due.get("start") if isinstance(due.get("start"), list) else []
        held = _store_held(due.get("held"))
        eligible = due.get("eligible") if _count(due.get("eligible")) else len(start)
        asked = 0
        for card in start:
            # Every card the store listed is counted once: started, or held for one reason. A held one is
            # never asked for: the limits below stop the asks exactly where they always did.
            if open_now >= MAX_OPEN:
                _hold(held, "capacity")
                continue
            if asked >= PER_PASS:
                _hold(held, "per_pass")
                continue
            if not isinstance(card, dict) or not isinstance(card.get("card"), str) or not _CARD_RE.fullmatch(card["card"]):
                _hold(held, "not_a_card")
                continue
            kind = card.get("kind") if card.get("kind") in ("engine", "lab") else "engine"
            body = {"schema": 1, "key": f"lead-start/{card['card']}/{self._day()}", "op": "start", "card": card["card"], "kind": kind}
            status, answer = self.store("POST", "/v1/builders", body)
            result = (answer or {}).get("status") if status == 202 else ((answer or {}).get("error") or {}).get("code", "refused")
            self.lead.log.say(event="building", result=result, op="start", card=card["card"], status=status)
            asked += 1
            if status == 202 and result == "queued":
                out["started"] += 1
                open_now += 1
            else:
                _hold(held, _why_refused(status, result))
                if status != 202:
                    out["refused"] += 1
        self.report = {"eligible": eligible, "held": {k: v for k, v in held.items() if v}, "started": out["started"], "open": open_now}
        self.lead.log.say(event="building", result="report", **self.report)
        for item in due.get("queue") if isinstance(due.get("queue"), list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("pr"), str) or not _PR_RE.fullmatch(item["pr"]):
                continue
            body = {"schema": 1, "key": "lead-queue/" + item["pr"].replace("#", ":"), "op": "queue_pr", "pr": item["pr"],
                    **({"builder": item["builder_id"]} if isinstance(item.get("builder_id"), str) else {})}
            status, answer = self.store("POST", "/v1/builders", body)
            result = (answer or {}).get("status") if status == 202 else ((answer or {}).get("error") or {}).get("code", "refused")
            self.lead.log.say(event="building", result=result, op="queue_pr", pr=item["pr"], status=status)
            out["queued"] += status == 202 and result == "queued"
        return out

    def run(self, stop: threading.Event) -> None:
        delay = 60.0
        while not stop.wait(delay):
            if not self.enabled:
                delay = POLL_SECONDS
                continue
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="building", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
