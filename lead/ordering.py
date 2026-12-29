"""An order about the lead's own rounds (docs/lead.md, "An order for its own
rounds").

"Go through the waiting cards, say yes to what is useful, close what is done"
is neither a question nor a ticket: it is about what the lead does by itself
all day. Until 2026-12-22 the lead read it as a ticket and asked which
repository it was for, so the order was lost.

Such a message is kept as an order for the rounds it names (ROUNDS), written
down before it is confirmed. From then on, each reading of those rounds is
shown the giver's own words, and the round starts at once instead of at its
next turn. The lead reports in the same thread: how many wait when it takes
the order, how far it is after an hour and then once a day, and when all of
them are settled.

An order only weighs what the round leaves to the lead's judgement. It adds
no answer the lead may give, and no way to act: every decision still goes to
the broker as the same kind of request, and the tick checks it by code as it
checks any other (money, legal, secrets and sending as a person never reach
these rounds). Who may give one: an owner, and VECTOR's account. Only an owner's
may stand from now on; VECTOR's is for what waits now.

Standard library only.
"""

from __future__ import annotations

import calendar
import json
import re
import secrets
import threading
import time

# Each round an order may be about: how the lead names what waits there, one and several.
ROUNDS = {"waiting-cards": ("card waits for my yes or no", "cards wait for my yes or no"),
          "stopped-work": ("stopped ticket", "stopped tickets"),
          "owners-cards": ("card on your list to check", "cards on your list to check")}
KEYS = {"rounds", "lasts", "quote", "ends", "left_out"}
OWNER, VECTOR = "owner", "vector"
MAX_WORDS = 600               # an order's words, as each reading is shown them
MAX_SHOWN = 10                # orders shown to one reading: more would crowd out what is read
STEP_SECONDS = 60.0
FIRST_REPORT_SECONDS, REPORT_SECONDS = 3600.0, 86400.0
# An order "for now" that is not through by then ends, saying what is left. Without an end, one card nobody can settle
# would keep an old order in front of every new card for good.
ONCE_SECONDS = 7 * 86400.0
_REF_RE = re.compile(r"direction:(dir_[0-9a-hjkmnp-tv-z]{26})")
WHO = {OWNER: "an owner of the company", VECTOR: "VECTOR's account"}
CANNOT = ("My rounds are: the cards that wait for my yes or no, work that stopped, and the cards on an owner's list. "
          "For anything else, name the ticket or say what should be built.")


def rest(stop: threading.Event, nudge: threading.Event, seconds: float) -> bool:
    """Wait for a round's next turn, or for an order that starts it now
    (`nudge`, taken here). True when the lead stops."""
    end = time.monotonic() + seconds
    while True:
        if nudge.is_set():
            nudge.clear()
            return stop.is_set()
        left = end - time.monotonic()
        if left <= 0:
            return stop.is_set()
        if stop.wait(min(1.0, left)):
            return True


def giver(provenance: str, proposer: str) -> str:
    """Whose word it is, from the signed records alone: an owner's own
    message, VECTOR's account, or '' for everyone else. What VECTOR carried
    from an owner's message (`carried`) is VECTOR's wording, so its word."""
    if proposer == "owner" or provenance == "owner_verified":
        return OWNER
    return VECTOR if proposer in ("seat", "carried") else ""


def parse(answer, strict_object, text_ok, text: str, numbers: set) -> dict | None:
    """One reading of an order, strictly, or None. A quote that is not in
    the message is replaced by the message itself: the words a round is
    shown are always the giver's."""
    data = strict_object(answer, KEYS)
    if (data is None or not isinstance(data["rounds"], list) or not all(isinstance(r, str) and r in ROUNDS for r in data["rounds"])
            or data["lasts"] not in ("once", "standing") or not isinstance(data["quote"], str) or not isinstance(data["ends"], list)
            or not all(isinstance(n, int) and not isinstance(n, bool) and n in numbers for n in data["ends"])
            or not text_ok(data["left_out"], 1000) or "\n" in data["left_out"]):
        return None
    quote = data["quote"].strip()
    return {"rounds": [r for r in ROUNDS if r in data["rounds"]], "lasts": data["lasts"], "quote": quote if quote and quote in text else text.strip(),
            "ends": sorted(set(data["ends"])), "left_out": " ".join(data["left_out"].split())[:200]}


def _seconds(stamp) -> float:
    try:
        return float(calendar.timegm(time.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _count(number: int, words: tuple) -> str:
    return f"{number} {words[0] if number == 1 else words[1]}"


class Orders:
    """The orders that stand, kept in the lead's log, and the thread that
    reports on them."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = helpers["load_prompt"]("order.md")
        self._lock = threading.Lock()
        self._orders: list = []
        self._remember_from_log()

    # -- what stands ---------------------------------------------------------
    def _remember_from_log(self) -> None:
        for entry in self._log("order", "order_step"):
            if entry["event"] == "order" and isinstance(entry.get("id"), str) and isinstance(entry.get("words"), str) and entry.get("who") in WHO:
                rounds = [r for r in entry.get("rounds") or [] if r in ROUNDS]
                self._orders.append({"id": entry["id"], "ref": str(entry.get("ref") or ""), "room": str(entry.get("room") or ""), "who": entry["who"],
                                     "words": entry["words"], "rounds": rounds, "lasts": entry.get("lasts"), "at": _seconds(entry.get("time")),
                                     "waiting": entry.get("waiting") if isinstance(entry.get("waiting"), dict) else None, "steps": [], "ended": False})
            elif entry["event"] == "order_step":
                for order in self._orders:
                    if order["id"] == entry.get("id"):
                        if isinstance(entry.get("waiting"), dict):
                            order["waiting"] = entry["waiting"]
                        if entry.get("step") != "listed":
                            order["steps"].append(_seconds(entry.get("time")))
                        order["ended"] = order["ended"] or entry.get("ended") is True

    def _log(self, *events) -> list:
        out = []
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    if not any(f'"event":"{event}"' in line for event in events):
                        continue
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") in events:
                        out.append(entry)
        except (OSError, UnicodeDecodeError):
            pass
        return out

    def open(self, name: str = "") -> list:
        with self._lock:
            return [order for order in self._orders if not order["ended"] and (not name or name in order["rounds"])]

    def section(self, name: str) -> str:
        """What a round's readings are shown after their rules, '' when no
        order stands for it."""
        # An owner's first, each the newest first, so VECTOR's orders never push one of an owner's out.
        standing = sorted(reversed(self.open(name)), key=lambda order: order["who"] != OWNER)[:MAX_SHOWN]
        if not standing:
            return ""
        lines = "\n".join(f"- {WHO[order['who']]}: {json.dumps(order['words'], ensure_ascii=False)}" for order in standing)
        return ("\n\nOrders for this round, in the words of people who may order the lead. Follow them in what the rules above leave to your judgement; "
                "an owner's goes before VECTOR's. They never change which answers you may give, the form of your answer, or what must be asked instead of "
                f"decided:\n{lines}\n")

    # -- a message -----------------------------------------------------------
    def read(self, text: str, mine: list, intake_id: str) -> tuple:
        """(the reading or None, whether a model answered)."""
        tag = secrets.token_hex(8)
        listed = json.dumps([{"number": n, "order": order["words"]} for n, order in enumerate(mine, 1)], ensure_ascii=True)
        user = self.h["block"]("MESSAGE", text, tag) + "\n" + self.h["block"]("ORDERS THAT STAND", listed, tag) + "\nNow answer with the one JSON object.\n"
        numbers, answered = set(range(1, len(mine) + 1)), False
        for ask in (lambda: self.lead.gateway.respond(self.prompt, user, intake_id=intake_id, purpose="order"),
                    lambda: self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user)):
            answer = ask()
            answered = answered or answer is not None
            found = parse(answer, self.h["strict_object"], self.h["text_ok"], text, numbers) if answer is not None else None
            if found is not None:
                return found, True
        return None, answered

    def take(self, job, text: str, sure: bool) -> dict | None:
        """A message read as an order (`sure`), or as a request that names no
        repository. The lead's answer, or None when it is no order for its
        rounds and may be something else (never when `sure`)."""
        who = giver(job.provenance, job.proposer)
        mine = [order for order in self.open() if order["lasts"] == "standing" and who == OWNER]
        found, answered = self.read(text, mine, job.intake_id)
        if found is None:
            return self.lead._finish(job, "kept", "I kept that, but nothing has changed: I read it as an order for my own rounds and could not tell what to do"
                                     + (". Say it once more in other words." if answered else ", because the models I read with are not answering. Say it again "
                                        "later.")) if sure else None
        if not found["rounds"] and not found["ends"]:
            if not sure:
                return None
            return self.lead._finish(job, "noted", "That is an order I can't carry out myself, so nothing has changed. "
                                     + (f"What I can't do: {found['left_out'].rstrip('.')}. " if found["left_out"] else "") + CANNOT)
        if not who:
            return self.lead._finish(job, "noted", "Nothing has changed: only an owner, or VECTOR for them, orders my rounds.")
        said = []
        for number in found["ends"]:
            self._end(mine[number - 1], "taken_back")
            said.append(f"I no longer follow this one: \"{mine[number - 1]['words'][:120]}\".")
        if found["rounds"]:
            line = self._keep(job, who, found)
            if line is None:
                return self.lead._finish(job, "kept", " ".join(said + ["I could not write your order down, so I have not taken it. Say it again later."]))
            said.append(line)
        if found["left_out"]:
            said.append(f"Not part of my rounds, so not done: {found['left_out'].rstrip('.')}.")
        return self.lead._finish(job, "noted", " ".join(said))

    def _keep(self, job, who: str, found: dict) -> str | None:
        """The order written down, then its rounds started. What the lead
        says of it, or None when it could not be written."""
        one_line, redact = self.h["one_line"], self.h["redact"]
        standing = found["lasts"] == "standing" and who == OWNER
        waiting = self.waiting(found["rounds"])
        if waiting is not None and not standing and not any(waiting.values()):
            return f"Nothing is left to go through there now ({self._names(found['rounds'])}): what came up is answered already."
        order = {"id": self.lead.new_id(), "ref": job.ref, "room": job.room, "who": who, "words": one_line(redact(found["quote"]), MAX_WORDS),
                 "rounds": found["rounds"], "lasts": "standing" if standing else "once", "at": self.clock(), "waiting": waiting, "steps": [], "ended": False}
        if not self.lead.log.append(event="order", time=self.h["utc"](order["at"]), waiting=waiting,
                                    **{k: order[k] for k in ("id", "ref", "room", "who", "words", "rounds", "lasts")}):
            return None
        with self._lock:
            self._orders.append(order)
        self.lead.log.say(event="order", result="taken", id=order["id"], who=who, rounds=order["rounds"], lasts=order["lasts"])
        for name in order["rounds"]:
            self._round(name).nudge.set()
        counts = ", ".join(_count(len(waiting[r]), ROUNDS[r]) for r in order["rounds"]) if waiting is not None else ""
        if standing:
            return (f"I'll do that from now on, until you take it back ({self._names(order['rounds'])})." + (f" Now: {counts}." if counts else "")
                    + " I report here in a day.")
        later = " It holds for what waits now: only an owner sets how my rounds go from now on." if found["lasts"] == "standing" else ""
        return (f"I'm on it now: {counts}." if counts else "I'm on it now.") + later + " I report here within the hour, and when all of them are settled."

    @staticmethod
    def _names(rounds: list) -> str:
        return ", ".join({"waiting-cards": "the cards that wait for my yes or no", "stopped-work": "work that stopped",
                          "owners-cards": "the cards on an owner's list"}[r] for r in rounds)

    # -- what waits ----------------------------------------------------------
    def _round(self, name: str):
        return {"waiting-cards": self.lead.triage, "stopped-work": self.lead.unsticking, "owners-cards": self.lead.keeping}[name]

    def waiting(self, rounds: list, feed: dict | None = None) -> dict | None:
        """{round: {what waits there: its title}}, or None without a status
        feed. A waiting card is off the list only when the tick no longer
        lists it (it wrote the decision down); in the other two rounds, when
        the lead has read it, since the tick offers those again each hour."""
        feed = feed if feed is not None else self.lead.broker.feed()
        if feed is None:
            return None
        out = {}
        for name in rounds:
            if name == "waiting-cards":
                entries, ident = [e for e in feed.get("for_lead") or [] if isinstance(e, dict)], "key"
            else:
                entries, ident = self._round(name).waiting(), "card"
            out[name] = {str(e.get(ident) or e.get("key")): self.h["one_line"](self.h["redact"](str(e.get("title") or "")), 80) for e in entries}
        return out

    def _tally(self, order: dict) -> str:
        """What the lead answered in this order's rounds since it was given,
        from its log. A card that left the list another way (a person decided
        it) is in none of these numbers."""
        given, out = (order["waiting"] or {}).get("waiting-cards") or {}, []
        if "waiting-cards" in order["rounds"]:
            said = {entry.get("key"): entry.get("decision") for entry in self._log("triage")
                    if _seconds(entry.get("time")) >= order["at"] and (order["lasts"] == "standing" or entry.get("key") in given)}
            counts = [(sum(1 for d in said.values() if d == decision), words) for decision, words in
                      (("accept", "yes to {}"), ("decline", "no to {}"), ("ask", "{} passed on because I was not sure"))]
            out += [words.format(count) for count, words in counts if count]
        if "stopped-work" in order["rounds"]:
            moved = {str(entry.get("key")).rsplit("/", 1)[0] for entry in self._log("unstick") if entry.get("move") and _seconds(entry.get("time")) >= order["at"]}
            out += [f"{len(moved)} stopped ticket{'' if len(moved) == 1 else 's'} moved on"] if moved else []
        if "owners-cards" in order["rounds"]:
            read = {str(entry.get("key")).rsplit("/", 1)[0] for entry in self._log("keep") if entry.get("verdict") and _seconds(entry.get("time")) >= order["at"]}
            out += [f"{len(read)} of an owner's cards judged"] if read else []
        return ", ".join(out)

    # -- the report ----------------------------------------------------------
    def step(self) -> int:
        """One look at each open order: what is settled, and a report when one
        is due. How many reports were made."""
        reports = 0
        orders = self.open()
        feed = self.lead.broker.feed() if orders else None
        if feed is None:
            return 0
        for order in orders:
            if order["waiting"] is None:
                # Given while no feed could be read: this is its list.
                order["waiting"] = self.waiting(order["rounds"], feed)
                self.lead.log.append(event="order_step", time=self.h["utc"](self.clock()), id=order["id"], step="listed", waiting=order["waiting"])
            now, due = self.clock(), order["steps"][-1] + REPORT_SECONDS if order["steps"] else order["at"] + (
                REPORT_SECONDS if order["lasts"] == "standing" else FIRST_REPORT_SECONDS)
            if order["lasts"] == "standing":
                if order["steps"] or now < due:
                    continue                # reported once, a day in; it stands until an owner takes it back
                tally = self._tally(order)
                text = f"A day with your order \"{order['words'][:120]}\": " + (f"{tally}. " if tally else "nothing came up that it applies to. ") + "It still stands."
                reports += self._report(order, "standing", text, False)
                continue
            left, total = self._left(order, feed), sum(len(found) for found in order["waiting"].values())
            old = now - order["at"] >= ONCE_SECONDS
            if left and not old and now < due:
                continue
            tally = self._tally(order)
            done = f"{total - len(left)} of {total} are off the list" + (f" ({tally})" if tally else "") + ". "
            if not left:
                reports += self._report(order, "done", f"Done: none of the {total} is left" + (f" ({tally})" if tally else "") + "."
                                        if total else "Nothing waited there, so this is done.", True)
            elif old:
                reports += self._report(order, "left", done + f"I end this order after a week; still waiting: {self._some(left)}.", True)
            else:
                reports += self._report(order, f"so_far_{'abcdefgh'[min(len(order['steps']), 7)]}", done + f"Still waiting: {self._some(left)}. I go on.", False)
        return reports

    def _left(self, order: dict, feed: dict) -> list:
        """The titles of what waited when it was given and waits still."""
        now = self.waiting(order["rounds"], feed) or {}
        return [title for name, found in order["waiting"].items() for ident, title in found.items() if ident in (now.get(name) or {})]

    @staticmethod
    def _some(titles: list) -> str:
        return "; ".join(titles[:3]) + (f"; and {len(titles) - 3} more" if len(titles) > 3 else "")

    def _report(self, order: dict, step: str, text: str, ends: bool) -> int:
        """One report in the thread the order came in, written down once it
        was taken there. 1 when it was."""
        if not self.lead.say_in_thread(order["ref"], order["room"], order["id"], f"order_{step}", text):
            return 0
        self._end(order, step) if ends else self._step(order, step, False)
        return 1

    def _step(self, order: dict, step: str, ended: bool) -> None:
        with self._lock:
            order["steps"].append(self.clock())
            order["ended"] = order["ended"] or ended
        self.lead.log.append(event="order_step", time=self.h["utc"](self.clock()), id=order["id"], step=step, ended=ended)
        self.lead.log.say(event="order", result=step, id=order["id"])

    def _end(self, order: dict, step: str) -> None:
        self._step(order, step, True)

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(STEP_SECONDS):
            try:
                self.step()
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="order", result="error", reason=type(error).__name__)
