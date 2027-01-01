"""What VECTOR asked for, on the tick's side (docs/sessions.md, "VECTOR's
rounds").

VECTOR, on its rounds, asks for one thing to be looked at now: `start` a
ticket, or have the Lead `unstick` stopped work or `decide` an item on its
lane. An ask changes the order and nothing else. A ticket goes first in the
one order (workorder.py ASKED), under every check a start has; the Lead's
entries go first in the status feed's lists it reads anyway, with the ask's
id on them (`ask`), and the Lead answers those itself (lead/vectorasks.py).

The tick answers the rest, each with a plain line VECTOR and the owner read:
a start once a ghost started it (Act), or why grooming cannot start it; and
an ask to the Lead about something the Lead is not offered at all.
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import groom as groom_mod, markers, prompts

MOVES = ("start", "unstick", "decide")
ID_RE = re.compile(r"vra_[0-9a-f]{24}")
REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
CARD_RE = re.compile(r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}")
MAX_LINE = 300                     # the store's own limit (sessions/rounds.py)
# How long an ask to the Lead may wait to be found before the tick says there is nothing to act on: the tracker's and
# GitHub's listings lag what the store saw.
SETTLES = timedelta(hours=1)
STARTED = "A ghost has started on it."
# Not started this tick for want of room or of a reading, so the ask stays open: every other reason is an answer.
NO_ANSWER = frozenset({"waits-for-room", "repo-full", "fill-cap", "system-cap", "no-text", "blockers-unread", "alarm-unknown", "event.workload_open", "event.open_at_once",
                       "started", "review", "part", "done"})
# Of them, the ones that end with a free place: what comes next (planner `next_up`) names nothing grooming left for another.
ROOM = frozenset({"waits-for-room", "fill-cap", "system-cap", "event.workload_open", "event.open_at_once"})
# Grooming's reasons that its own list of words (groom.REASON_WORDS) lacks.
MORE_WORDS = {"alarm-quiet": "it is an alert's fix, and its alert does not fire now", "owner-act": "only the owner can do it"}
# A ready ticket's waits (planner `wait` kinds) that end by themselves: `working` too, which also says "marked, its run not here yet".
WAITS = frozenset({"queued", "ledger", "working"})


def read(document) -> list[dict]:
    """The asks of `asks.json`, in VECTOR's order, each of its shape."""
    out = []
    for ask in (document or {}).get("asks") or [] if isinstance(document, dict) else []:
        if not isinstance(ask, dict) or ask.get("move") not in MOVES or not isinstance(ask.get("id"), str) or not ID_RE.fullmatch(ask["id"]) \
                or not isinstance(ask.get("ref"), str) or not REF_RE.fullmatch(ask["ref"]):
            continue
        try:
            at = markers.parse_time(ask.get("asked_at"))
        except (TypeError, ValueError, AttributeError):
            continue
        card = ask.get("card") if isinstance(ask.get("card"), str) and CARD_RE.fullmatch(ask["card"]) else ""
        out.append({"id": ask["id"], "move": ask["move"], "ref": ask["ref"], "at": at, "card": card})
    return out


class Asks:
    """The planner's part (mixed into planner._Planner)."""

    vector_asks: list = []

    def asked_place(self, ref: str) -> int | None:
        """The ticket's place among what VECTOR asked to start, or None."""
        return next((n for n, ask in enumerate(a for a in self.vector_asks if a["move"] == "start") if ask["ref"] == ref), None)

    def copies(self) -> dict:
        """{ref: (repository, issue)} of the newest GitHub copy of each item."""
        return {line["ref"]: (line["repo"], line["issue"]) for lines in self.ticket_lines.values() for line in lines
                if line.get("ref") and self.lead_line_ok(line)}

    def asked_cards(self) -> dict:
        """{repo#issue: the ask's id} of the stopped work VECTOR asked the Lead to move, in its order."""
        copies, out = self.copies(), {}
        for ask in self.vector_asks:
            if ask["move"] == "unstick":
                card = ask["card"] or "{}#{}".format(*copies[ask["ref"]]) if ask["card"] or ask["ref"] in copies else ""
                if card:
                    out.setdefault(card, ask["id"])
        return out

    def asked_keys(self) -> dict:
        """{the Lead's triage key: the ask's id} of the items VECTOR asked it to decide: the key of a
        proposal the system filed, and the item's own."""
        wanted = {ask["ref"]: ask["id"] for ask in self.vector_asks if ask["move"] == "decide"}
        out: dict = {}
        for doc in self.docs.values() if wanted else ():
            for project in (doc.get("projects") or []) if isinstance(doc, dict) else []:
                for row in (project.get("backlog") or []) if isinstance(project, dict) else []:
                    ask = wanted.get(f"{project.get('identifier')}-{row.get('sequence_id')}") if isinstance(row, dict) else None
                    if ask:
                        out.update({key: ask for key in (row.get("key"), f"plane/{row.get('id')}") if key})
        return out

    def merged_waiting(self) -> set:
        """The items whose change is merged and not live yet (their `shipping:` label)."""
        return {f"{project.get('identifier')}-{row.get('sequence_id')}" for doc in self.docs.values() if isinstance(doc, dict)
                for project in doc.get("projects") or [] if isinstance(project, dict) for row in project.get("backlog") or []
                if isinstance(row, dict) and any(str(label).startswith("shipping:") for label in row.get("labels") or [])}

    def settle_asks(self) -> list[dict]:
        """What came of each ask the tick can speak for; and the start of a
        ticket VECTOR asked for carries the ask, so Act says it once a run
        exists. Decides nothing: it reads what the tick decided."""
        if not self.vector_asks:
            return []
        copies, merged, out = self.copies(), self.merged_waiting(), []
        works = [a for a in self.actions if a.get("type") == "work"]
        offered = {entry.get("ask") for entry in self.lead_queue + self.unstick_queue}
        moved = {a.get("card") for a in self.actions if a.get("type") == "unstick"}
        # What the Lead may move or decide and this tick had no place for: more can be asked than one tick reads (2026-12-23:
        # 40 asked about, 32 read), and "no move for it" would be false.
        may = set(self.lead_may() or ()) | self.unstick_later

        def say(ask: dict, result: str, line: str) -> None:
            out.append({"id": ask["id"], "result": result, "line": prompts.one_line(line, MAX_LINE)})

        for ask in self.vector_asks:
            repo, number = copies.get(ask["ref"], ("", 0))
            if ask["move"] != "start":
                card = ask["card"] or (f"{repo}#{number}" if repo else "")
                if ask["id"] in offered | self.asks_listed or card and card in moved:
                    continue
                if ask["move"] == "unstick" and card in may:
                    continue        # its turn comes by itself, and a refused ask isn't made again
                if ask["move"] == "unstick" and ask["ref"] in merged:
                    say(ask, "refused", "Its change is merged and waits to go live. The Lead has no way to speed that up.")
                    continue
                # A list Plan had no time for, or could not read, says nothing (2026-12-23: four of 14 whole Plans left the stopped work out).
                if ask["move"] not in self.lists_made or self.now - ask["at"] < SETTLES:
                    continue
                say(ask, "refused", "The Lead has nothing to decide on it now: it isn't on the Lead's list any more, or the Lead has answered it already."
                    if ask["move"] == "decide" else "The Lead has no move for it: nothing there is stopped in a way it can change.")
                continue
            going = next((a for a in works if (a.get("repo"), a.get("issue")) == (repo, number) and number or a.get("subject") == f"plane:{ask['ref']}"), None)
            if going is not None:
                going["vector_ask"] = ask["id"]
                continue
            if repo and number in (self.open_issues.get(repo) or {}):
                wait = next((w for w in self.waiting if (w["repo"], w["number"]) == (repo, number)), None)
                if (repo, number) in self.active_work:
                    if (repo, number) not in self.forge_unanswered:     # one the lab's forge has no run of yet stays asked for
                        say(ask, "done", STARTED)
                elif wait and wait["kind"] not in WAITS:
                    say(ask, "refused", f"It can't start now: {wait['why']}")
                continue
            why = self.groom_why.get(ask["ref"])
            if why and why not in NO_ANSWER:
                say(ask, "refused", f"It can't start now: {groom_mod.REASON_WORDS.get(why) or MORE_WORDS.get(why) or 'grooming holds it back'}")
        return out
