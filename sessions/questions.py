"""The question on every waiting card (docs/sessions.md, "The question a card
asks").

A card in Needs you or Waiting used to say why it waits (`held {class, words,
who}`) and no more, and most cards did not say even that, so a screen guessed
from the reason. Each waiting card the store sends now carries, inside its
`held`:

    question        what is being decided, in one plain line
    recommendation  the answer the system recommends, or null (none is known)
    who             who it waits on: founder, vector, builder, system, ghost,
                    reviewer, or nobody
    expires_at      when the system acts by itself if nobody answers, or when
                    the hold ends; null when no time is known
    on_expiry       what happens then, or that no time is known
    known           false when the store does not know what it waits for
    kind            what the card is to the person reading it: decision,
                    review, permission or report (KINDS, `kind_of`)
    group           cards waiting on the same person for the same decision

Built from what the store already holds (the snapshot's `held`, `ask`,
`until`, its lane, and the card's `mover`), in fixed words per class: never a
model's words, never a guess. When nothing is known, it says so. Standard
library only.
"""

from __future__ import annotations

import hashlib
import re

__all__ = ["WAITING_LANES", "QUESTIONS", "KINDS", "kind_of", "held_of", "for_request", "groups"]

# The lanes where a card waits (a person's, or the system's).
WAITING_LANES = ("needs_you", "lead", "proposed", "waiting", "not_yet")
WHO = ("ghost", "reviewer", "vector", "founder", "builder", "system", "nobody")
# Who a card waits on, from what moves it (waitwords.MOVERS), for a card the tick did not class.
_MOVER_WHO = {"queue": "system", "ticket": "system", "schedule": "system", "doctor": "system", "ghost": "ghost", "reviewer": "reviewer",
              "vector": "vector", "builder": "builder", "founder": "founder", "nobody": "nobody"}
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})")

# Each class of the tick's (agentlib/held.py): (the question, the recommended answer).
QUESTIONS = {
    "stuck": ("How should this stopped work go on?", "Let VECTOR move it on: a narrower try, the other writer, or drop it"),
    "blocked": ("What answer does it need to go on?", "Let VECTOR rule on its question, or answer it yourself"),
    "has-pr": ("Is its open pull request ready to land?", "Nothing to do: the reviewer decides"),
    "parked": ("Has what it waits on happened yet?", "Nothing to do: it starts by itself when that happens"),
    "split": ("Are the parts before it done?", "Nothing to do: it starts when the part before it lands"),
    "needs-split": ("How should it be cut down?", "Let VECTOR narrow or split it"),
    "size": ("Is it small enough to start?", "Nothing to do: the size check decides"),
    "needs-file": ("Should the file it needs be opened to it?", "Let VECTOR open the file or narrow the work"),
    "cannot-pass": ("Can it pass as it is written?", "Let VECTOR narrow it to what can pass, or close it"),
    "base-red": ("Is its default branch green again?", "Nothing to do: it starts once the branch's checks pass"),
    "for-builder": ("Who changes the file a ghost cannot open?", "A builder takes it"),
    "paused": ("Should it start again?", "Resume it when you want it to go on"),
    "untrusted": ("Should this work start?", "Start it only if you trust who asked for it"),
    "outside": ("Should a ghost or the outside lane's own agents take it?", "Take the outside lane's label off for a ghost, or the start label off to leave it to the lane"),
    "ledger": ("Where are its run records?", "Nothing to do: the system finds its records again"),
    "queued-slots": ("When is a work slot free?", "Nothing to do: it starts when a ghost is free"),
    "queued-tick": ("When does the next start come?", "Nothing to do: it starts on a coming tick"),
    "queued-account": ("When does an account have room?", "Nothing to do: it starts when an account's usage resets"),
    "queued-read": ("Can the tick read it next time?", "Nothing to do: the next tick reads it again"),
    # A path the infrastructure broke is held (#3097, agentlib/held.py `queued-infra`).
    "queued-infra": ("When does the held path open again?",
                     "Nothing to do: the hold lifts at its time, at GitHub's reset, or when a run on the path ends well"),
    "job-labels": ("Should this label count?", "Set the label yourself, or leave it: what a job on the lab's forge did to it counts for nothing."),
    "queued-forge": ("When can it run on the lab's forge?", "Nothing to do: it starts once its workflow is there and `forge_runs` lists it"),
    "needs-lane": ("Where can it run?", "A builder gives it the lane it needs"),
    # A price, a promise or legal wording (docs/security.md, "A promise, a price or a legal page").
    "public-words": ("Who writes the public words?", "The coordinator reads them first, or hands them to a builder"),
    # An edit or a label on the lab forge nobody was told of (the broker was away).
    "not-told": ("Is its text what was asked for?", "Read it as it is now, then take the ready label off and put it on again"),
    "review": ("Does the change pass review?", "Nothing to do: the reviewer decides"),
    "checks": ("Do its checks pass?", "Nothing to do: it goes on when its checks finish"),
    "merging": ("Does it merge cleanly?", "Nothing to do: it merges by itself"),
    "working": ("Is the ghost done yet?", "Nothing to do: a ghost is on it"),
    "unexplained": ("Why did the tick not look at it?", "Nothing to do: the next tick looks at it"),
}
# A stop that is a founder's to decide (triage put it in the owner's lane): his answer, not VECTOR's.
FOUNDER = {"stuck": "Choose how it goes on: a narrower try, hand it over, or drop it", "blocked": "Answer its question"}
UNKNOWN = "Nobody has said what it waits for"
PROPOSAL = ("Should this proposal go ahead?", None)
# What happens when nobody answers and no time is known, by who has it.
NO_TIME = {
    "founder": "No closing time: it waits for a founder's answer",
    "vector": "No closing time: VECTOR is offered it on a coming tick",
    "builder": "No closing time: it waits for a builder",
    "system": "No closing time: it goes on by itself when what it waits for happens",
    "ghost": "No closing time: it goes on when the ghost is done",
    "reviewer": "No closing time: it goes on when the reviewer is done",
    "nobody": "No closing time, and nobody has it: VECTOR is offered it once it has waited unchanged for hours",
}
REQUEST_EXPIRY = "The question closes: nothing is approved when it does"


# What a card is to its reader, the desktop's label on it (decided for ticket 911):
#   permission  someone must open or allow something before it can go on
#   review      a change is being judged: the reviewer, its checks, its merge
#   decision    someone must choose: a founder's or VECTOR's question, a stop, a proposal
#   report      nothing to answer: the system moves it by itself, or no one has said
KINDS = ("decision", "review", "permission", "report")
PERMISSION = ("needs-file", "for-builder", "untrusted", "paused", "needs-lane", "public-words", "outside", "not-told")
REVIEW = ("review", "has-pr", "checks", "merging", "working")
DECISION = ("stuck", "blocked", "needs-split", "size", "cannot-pass")


def kind_of(cls: str, who: str, lane) -> str:
    """The card's kind, from its class first, then whose it is and its lane:
    a permission or review class is that whoever has it; a decision class,
    a proposal, or any card a founder or VECTOR must answer is a decision;
    the rest (queued, parked, split, the ledger, unknown) is a report."""
    if cls in PERMISSION:
        return "permission"
    if cls in REVIEW:
        return "review"
    if cls in DECISION or lane == "proposed" or who in ("founder", "vector"):
        return "decision"
    return "report"


def _class_of(lane: str, snap: dict) -> str | None:
    """The class of a card the tick did not class, from its snapshot's own
    words (the ones waitwords.live reads), or None."""
    actor, waiting, phrase = snap.get("next_actor"), snap.get("waiting_on"), str(snap.get("phrase") or "")
    if lane == "not_yet" or phrase.startswith("Parked"):
        return "parked"
    if lane in ("needs_you", "lead"):
        return "stuck"
    if actor == "quota" or waiting == "account_reset":
        return "queued-account"
    if waiting == "free_slot" or phrase.startswith("Queued"):
        return "queued-slots"
    if actor == "reviewer" or waiting == "reviewer":
        return "review"
    if phrase.startswith("Split"):
        return "split"
    if phrase.startswith("For a builder"):
        return "for-builder"
    if phrase.startswith("Paused"):
        return "paused"
    return None


def _group(cls: str, who: str, question: str) -> str:
    return f"{cls}/{who}/" + hashlib.sha256(question.encode("utf-8")).hexdigest()[:12]


def held_of(lane, snapshot: dict | None, mover: str | None = None) -> dict | None:
    """A waiting card's `held`, with its question (above), or None for a
    card that does not wait (working, done, no lane)."""
    if lane not in WAITING_LANES:
        return None
    snap = snapshot or {}
    sent = snap.get("held") if isinstance(snap.get("held"), dict) else {}
    cls = sent.get("class") if isinstance(sent.get("class"), str) else None
    if cls is None:
        # The tick sent no class (an older record, or not the feed's): its own words, else unknown.
        cls = _class_of(lane, snap) or "other"
    known = cls != "other"
    who = sent.get("who") if sent.get("who") in WHO else None
    if who is None:
        who = ("founder" if lane in ("needs_you", "proposed") and snap.get("owner_level") is not False
               else "vector" if snap.get("triage_lane") == "lead" else _MOVER_WHO.get(mover or "", "nobody"))
    ask = snap.get("ask") if isinstance(snap.get("ask"), dict) else {}
    question, recommendation = QUESTIONS.get(cls) or (PROPOSAL if lane == "proposed" else (UNKNOWN, None))
    if lane == "proposed" and cls == "other":
        question, recommendation, known = PROPOSAL[0], PROPOSAL[1], True
    if who == "founder" and cls in FOUNDER:
        recommendation = FOUNDER[cls]
    if isinstance(ask.get("question"), str) and ask["question"].strip():
        question = " ".join(ask["question"].split())[:200]
    pick = ask.get("pick") if isinstance(ask.get("pick"), dict) else None
    if pick:
        label = next((c.get("label") for c in ask.get("choices") or [] if isinstance(c, dict) and c.get("id") == pick.get("choice")), None)
        if isinstance(label, str) and label:
            recommendation = label
    until = snap.get("until") if isinstance(snap.get("until"), str) and _TIME.fullmatch(snap["until"]) else None
    on_expiry = (("The account's usage resets and it starts by itself" if cls == "queued-account" else "The hold ends and it goes on by itself")
                 if until else NO_TIME[who])
    if not known and not pick:
        recommendation = None
    return {"class": cls, "words": sent.get("words") if isinstance(sent.get("words"), str) else (UNKNOWN if not known else None), "who": who,
            "kind": kind_of(cls, who, lane),
            "question": question, "recommendation": recommendation, "expires_at": until, "on_expiry": on_expiry, "known": known,
            "group": _group(cls, who, question)}


def for_request(row: dict) -> dict:
    """An open request's `held` (the Command Center's request cards): its own
    question, the option it recommends, and when it closes."""
    question = " ".join(str(row.get("question") or "").split())[:200] or "A question for you"
    recommendation = next((o.get("label") for o in row.get("options") or [] if isinstance(o, dict) and o.get("id") == row.get("recommendation")), None)
    due = row.get("expires_at") if isinstance(row.get("expires_at"), str) else None
    return {"class": "blocked", "words": "waits for an answer", "who": "founder", "kind": "decision", "question": question,
            "recommendation": recommendation if isinstance(recommendation, str) else None, "expires_at": due,
            "on_expiry": REQUEST_EXPIRY if due else NO_TIME["founder"], "known": True, "group": _group("blocked", "founder", question)}


def groups(cards) -> list:
    """Cards waiting on the same person for the same decision, as one group
    each with its count, the largest first. The cards stay as they are."""
    out: dict = {}
    for card in cards:
        held = card.get("held") if isinstance(card, dict) else None
        if not isinstance(held, dict) or not held.get("group"):
            continue
        entry = out.setdefault(held["group"], {"group": held["group"], "class": held.get("class"), "who": held.get("who"), "kind": held.get("kind"),
                                               "question": held.get("question"), "recommendation": held.get("recommendation"), "count": 0,
                                               "session_ids": []})
        entry["count"] += 1
        if card.get("session_id") and card["session_id"] not in entry["session_ids"]:
            entry["session_ids"].append(card["session_id"])
    return sorted(out.values(), key=lambda g: (-g["count"], g["group"]))
