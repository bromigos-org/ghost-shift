"""VECTOR learns the owner's answers before it answers for him
(docs/sessions.md, "Learning"; docs/lead.md, "Learning the owner's answers").

- **Dry run.** For every card the owner is asked, the lead records what it
  would answer and why (`POST /v1/learn/predictions`) before he answers.
  When he answers, the store marks whether it matched, by the card's kind.
  Nothing changes for him.
- **Graduation on accuracy.** A kind may be offered to him only when, over
  its most recent `min_answers` answers, the lead matched at least
  `agreement_percent` of them (policy.yml `learning`, per business). Never a
  count alone.
- **His switch.** The offer is one card in the usual shape. He turns a kind
  on or off from it or from the list; an answer of his that overrides a
  decision the lead made counts against the kind and drops it back to the
  dry run when it falls below the bar.
- **Never eligible**: reserved requests (money, arming, funds, legal terms,
  secrets, sending in his name), a purchase (a request with a cost), a
  drafted job or goal change (his yes to a file), anything in the owner's
  own triage lane.
- **Lessons.** When he corrects a prediction in his own words, they are kept
  with the lead's one-line reading, and shown to the lead on the next card
  of that kind.

Standard library only; sessions.py calls it inside its own transactions.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

RESERVED = ("money", "arming", "funds", "legal", "secret", "send_as_person")
STATES = ("learning", "offered", "on", "off")
# The floors the store holds whatever a policy says (policy.py refuses less too).
MIN_ANSWERS_FLOOR, AGREEMENT_FLOOR = 10, 80
# What the lead may do by itself on a stop card once its kind is on: try
# again, or hand it to the coordinator. Never drop it, never narrow it with
# words of its own: those stay the owner's.
LEAD_STOP_CHOICES = ("retry", "handoff")
# Lead answers to a request only for one that asks for no follow-up work.
LEAD_OPTION_KINDS = ("choose", "alternative", "decline")
MAX_LESSONS_SHOWN = 10
LESSON_ID = re.compile(r"lsn_[0-9a-hjkmnp-tv-z]{26}")

# The kinds of stop, from the feed's plain sentences (agentlib/feed.py).
_STOPS = (
    (re.compile(r"^Reviewed and sent back"), "stop.sent_back", "a ticket the reviewer keeps sending back"),
    (re.compile(r"^Tried [0-9]+ times"), "stop.out_of_tries", "a ticket out of tries"),
    (re.compile(r"^Its checks still fail"), "stop.checks_failing", "a ticket whose checks keep failing"),
    (re.compile(r"^Marked stuck"), "stop.marked", "a ticket someone marked stuck"),
    (re.compile(r"^The ghost stopped because"), "stop.blocked", "a ghost's question on its ticket"),
)
LABELS = {
    **{kind: label for _pattern, kind, label in _STOPS},
    "stop.other": "another stopped ticket",
    "request.direction": "a ghost asking which way to go", "request.clarify": "a ghost's question", "request.priority": "a ghost asking what comes first",
    "request.design": "a ghost asking for a design call", "request.purchase": "a purchase", "draft.job": "a drafted job or goal",
    **{f"request.{c}": {"money": "money", "arming": "arming", "funds": "funds", "legal": "legal terms", "secret": "a secret",
                        "send_as_person": "sending in your name"}[c] for c in RESERVED},
}
NEVER = {**{f"request.{c}": "reserved" for c in RESERVED}, "request.purchase": "purchase", "draft.job": "owner_yes"}


def stop_kind(plain: str | None) -> str:
    for pattern, kind, _label in _STOPS:
        if pattern.search(plain or ""):
            return kind
    return "stop.other"


def request_kind(category: str, cost, schedule) -> str:
    if schedule:
        return "draft.job"
    if category in RESERVED:
        return f"request.{category}"
    if cost:
        return "request.purchase"
    return f"request.{category}"


def never_reason(kind: str, owner_lane: bool = False) -> str | None:
    """Why a card can never be the lead's to answer, or None."""
    if kind in NEVER:
        return NEVER[kind]
    return "owner_lane" if owner_lane else None


def label_of(kind: str) -> str:
    return LABELS.get(kind, kind)


def prediction_id(ids, tenant_id: str, card_key: str) -> str:
    return ids.anchored("prd", tenant_id, card_key)


# ------------------------------------------------------------------- the cards

def _latest_state(conn, tenant_id: str, session_id: str):
    return conn.execute("SELECT seq, payload FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'state.changed' ORDER BY seq DESC LIMIT 1",
                        (tenant_id, session_id)).fetchone()


def open_cards(conn, tenant_id: str, attention, limit: int = 10) -> list:
    """The cards the owner is asked now that the lead has not predicted:
    open requests he may answer (never a learning offer), and stopped
    sessions whose card asks a choice and is his (`owner_level` not false),
    with no choice queued. Oldest first."""
    out = []
    rows = conn.execute(
        "SELECT r.id, r.category, r.cost, r.schedule, r.question, r.scope, r.why, r.options, r.recommendation, r.checked, r.pick_why, r.created_at, "
        "r.continue_work, r.eligible FROM request r WHERE r.tenant_id = %s AND r.state = 'open' AND 'owner' = ANY(SELECT jsonb_array_elements_text(r.eligible->'roles')) "
        "AND r.order_kind IS NULL AND NOT EXISTS (SELECT 1 FROM learning_kind k WHERE k.tenant_id = r.tenant_id AND k.offer_request_id = r.id) "
        "AND NOT EXISTS (SELECT 1 FROM prediction p WHERE p.tenant_id = r.tenant_id AND p.card_key = 'request:' || r.id) "
        "ORDER BY r.created_at LIMIT %s", (tenant_id, limit)).fetchall()
    for (request_id, category, cost, schedule, question, scope, why, options, recommendation, checked, pick_why, created, cont, _eligible) in rows:
        kind = request_kind(category, cost, schedule)
        card = attention.card_for_request({"category": category, "options": options, "schedule": schedule, "why": why, "recommendation": recommendation,
                                           "pick_why": pick_why, "scope": scope, "question": question, "checked": checked})
        out.append({"card_key": f"request:{request_id}", "kind": kind, "label": label_of(kind), "never": never_reason(kind), "card": card,
                    "question": question, "at": created.isoformat().replace("+00:00", "Z"), "continue": bool(cont)})
    rows = conn.execute(
        "SELECT s.id, s.snapshot, s.purpose, s.updated_at FROM session s WHERE s.tenant_id = %s AND s.closed_at IS NULL "
        "AND s.snapshot->>'lane' = 'needs_you' AND jsonb_typeof(s.snapshot->'ask') = 'object' AND COALESCE(s.snapshot->>'owner_level', 'true') <> 'false' "
        "AND NOT EXISTS (SELECT 1 FROM choice c WHERE c.tenant_id = s.tenant_id AND c.session_id = s.id AND c.state = 'queued') "
        "ORDER BY s.updated_at LIMIT %s", (tenant_id, limit)).fetchall()
    for session_id, snapshot, purpose, updated in rows:
        state = _latest_state(conn, tenant_id, session_id)
        if state is None:
            continue
        key = f"stop:{session_id}:{state[0]}"
        if conn.execute("SELECT 1 FROM prediction WHERE tenant_id = %s AND card_key = %s", (tenant_id, key)).fetchone():
            continue
        kind = stop_kind((snapshot or {}).get("plain"))
        owner_lane = (state[1] or {}).get("triage_lane") == "owner"
        out.append({"card_key": key, "kind": kind, "label": label_of(kind), "never": never_reason(kind, owner_lane),
                    "card": attention.card_for_session(snapshot, purpose), "question": ((snapshot or {}).get("ask") or {}).get("question"),
                    "at": updated.isoformat().replace("+00:00", "Z"), "continue": None})
    out.sort(key=lambda c: c["at"])
    return out[:limit]


def card_now(conn, tenant_id: str, card_key: str, attention) -> dict | None:
    """The card a key names, as it is now, or None when it is gone (answered,
    expired, moved on, its choice already made)."""
    scheme, _, rest = card_key.partition(":")
    if scheme == "request":
        row = conn.execute("SELECT id, category, cost, schedule, options, state, continue_work, eligible, version, recommendation, why, scope, question, "
                           "checked, pick_why FROM request WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant_id, rest)).fetchone()
        if row is None or row[5] != "open" or "owner" not in ((row[7] or {}).get("roles") or []):
            return None
        kind = request_kind(row[1], row[2], row[3])
        return {"kind": kind, "never": never_reason(kind), "choices": [o.get("id") for o in row[4] or []], "options": row[4] or [], "request_id": row[0],
                "continue": bool(row[6]), "version": row[8], "session_id": None}
    if scheme == "stop":
        session_id, _, seq = rest.partition(":")
        row = conn.execute("SELECT snapshot, closed_at FROM session WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant_id, session_id)).fetchone()
        state = _latest_state(conn, tenant_id, session_id)
        if row is None or row[1] is not None or state is None or str(state[0]) != seq:
            return None
        snapshot = row[0] or {}
        if snapshot.get("lane") != "needs_you" or snapshot.get("owner_level") is False or not isinstance(snapshot.get("ask"), dict):
            return None
        kind = stop_kind(snapshot.get("plain"))
        return {"kind": kind, "never": never_reason(kind, (state[1] or {}).get("triage_lane") == "owner"),
                "choices": [c.get("id") for c in snapshot["ask"].get("choices") or []], "session_id": session_id, "request_id": None}
    return None


def card_key_of_session(conn, tenant_id: str, session_id: str) -> str | None:
    state = _latest_state(conn, tenant_id, session_id)
    return f"stop:{session_id}:{state[0]}" if state else None


# ------------------------------------------------------------------- the ledger

def kind_row(conn, tenant_id: str, kind: str, lock: bool = False):
    return conn.execute("SELECT state, offer_request_id, offered_at, min_answers, agreement_percent, switched_by, switched_at, offers FROM learning_kind "
                        "WHERE tenant_id = %s AND kind = %s" + (" FOR UPDATE" if lock else ""), (tenant_id, kind)).fetchone()


def state_of(conn, tenant_id: str, kind: str) -> str:
    row = kind_row(conn, tenant_id, kind)
    return row[0] if row else "learning"


def record(conn, ids, tenant_id: str, card_key: str, card: dict, choice: str, why: str, now: datetime) -> tuple:
    """The lead's prediction for one card, before the owner answers.
    (status, prediction_id): `recorded`, or `duplicate` for a card it
    predicted already."""
    pid = prediction_id(ids, tenant_id, card_key)
    found = conn.execute("SELECT id FROM prediction WHERE tenant_id = %s AND card_key = %s", (tenant_id, card_key)).fetchone()
    if found:
        return "duplicate", found[0]
    conn.execute("INSERT INTO prediction (tenant_id, id, card_key, card_kind, session_id, request_id, choice, why, choices, predicted_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, pid, card_key, card["kind"], card.get("session_id"), card.get("request_id"), choice, why, card["choices"], now))
    return "recorded", pid


def answered(conn, tenant_id: str, card_key: str, choice: str, now: datetime, words: str | None, lesson_id) -> dict | None:
    """The owner answered a card: did the lead's prediction match? Only a
    prediction made before he answered counts, once. His words, when it did
    not match, become a lesson."""
    # clock_timestamp(): the order of his answers, to the microsecond, is what "most recent" means.
    row = conn.execute("UPDATE prediction SET answered_choice = %s, answered_by = 'owner', matched = (choice = %s), answered_at = clock_timestamp() "
                       "WHERE tenant_id = %s AND card_key = %s AND answered_at IS NULL RETURNING id, card_kind, matched",
                       (choice, choice, tenant_id, card_key)).fetchone()
    if row is None:
        return None
    if not row[2] and words:
        add_lesson(conn, tenant_id, lesson_id(), row[1], row[0], words, now)
    settle(conn, tenant_id, row[1], now)
    return {"prediction_id": row[0], "kind": row[1], "matched": row[2]}


def acted(conn, tenant_id: str, prediction: str, choice: str, now: datetime) -> None:
    """The lead answered by itself (its kind is on). Not an agreement: only
    the owner's own answers and overrides are measured."""
    conn.execute("UPDATE prediction SET answered_choice = %s, answered_by = 'lead', answered_at = clock_timestamp() WHERE tenant_id = %s AND id = %s",
                 (choice, tenant_id, prediction))


def override(conn, tenant_id: str, prediction: str, now: datetime) -> str | None:
    """The owner overrode a decision the lead made: it counts against the
    kind (a disagreement in its most recent answers). Returns the kind."""
    row = conn.execute("UPDATE prediction SET matched = false, overridden = true, answered_at = clock_timestamp() WHERE tenant_id = %s AND id = %s "
                       "AND answered_by = 'lead' AND NOT overridden RETURNING card_kind", (tenant_id, prediction)).fetchone()
    if row is None:
        return None
    settle(conn, tenant_id, row[0], now)
    return row[0]


def recent(conn, tenant_id: str, kind: str, window: int) -> tuple:
    """(answers seen in all, agreed in the most recent `window`, how many
    that window holds, the latest answer's time)."""
    seen = conn.execute("SELECT count(*), max(answered_at) FROM prediction WHERE tenant_id = %s AND card_kind = %s AND matched IS NOT NULL",
                        (tenant_id, kind)).fetchone()
    last = conn.execute("SELECT matched FROM prediction WHERE tenant_id = %s AND card_kind = %s AND matched IS NOT NULL ORDER BY answered_at DESC, id DESC "
                        "LIMIT %s", (tenant_id, kind, window)).fetchall()
    return seen[0], sum(1 for (m,) in last if m), len(last), seen[1]


def qualifies(conn, tenant_id: str, kind: str, min_answers: int, agreement_percent: int) -> tuple:
    """(qualifies, agreed, of): over its most recent `min_answers` answers,
    at least `agreement_percent` matched, and there were that many."""
    _seen, agreed, of, _last = recent(conn, tenant_id, kind, min_answers)
    return of >= min_answers and agreed * 100 >= agreement_percent * of, agreed, of


def settle(conn, tenant_id: str, kind: str, now: datetime) -> None:
    """After an answer: a kind that is on (or offered) and has fallen below
    its bar goes back to the dry run."""
    row = kind_row(conn, tenant_id, kind, lock=True)
    if row is None or row[0] not in ("on", "offered") or row[3] is None:
        return
    ok, _agreed, _of = qualifies(conn, tenant_id, kind, row[3], row[4])
    if not ok:
        conn.execute("UPDATE learning_kind SET state = 'learning', switched_by = 'store', switched_at = %s WHERE tenant_id = %s AND kind = %s",
                     (now, tenant_id, kind))


def differences(conn, tenant_id: str, kind: str, window: int) -> list:
    """What would have differed, among the most recent answers: the lead's
    pick against his, by the choices' ids."""
    rows = conn.execute("SELECT choice, answered_choice, matched FROM prediction WHERE tenant_id = %s AND card_kind = %s AND matched IS NOT NULL "
                        "ORDER BY answered_at DESC, id DESC LIMIT %s", (tenant_id, kind, window)).fetchall()
    return [{"mine": r[0], "yours": r[1]} for r in rows if not r[2]][:3]


def add_lesson(conn, tenant_id: str, lesson_id: str, kind: str, prediction: str | None, words: str, now: datetime) -> str:
    renew_by = now.astimezone(timezone.utc).date() + timedelta(days=30)
    conn.execute("INSERT INTO lesson (tenant_id, id, card_kind, prediction_id, words, created_at, renew_by, fire_count) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, 0)", (tenant_id, lesson_id, kind, prediction, words[:500], now, renew_by))
    return lesson_id


def lessons_for(conn, tenant_id: str, kind: str, limit: int = MAX_LESSONS_SHOWN, *, for_prediction: bool = False) -> list:
    """His words for a kind, newest first, with the lead's reading: what
    the lead is shown on the next card of that kind."""
    rows = conn.execute("SELECT words, meaning, created_at, renew_by, fire_count, id FROM lesson "
                        "WHERE tenant_id = %s AND card_kind = %s AND (words <> '' OR meaning IS NOT NULL) "
                        "ORDER BY created_at DESC, id LIMIT %s", (tenant_id, kind, limit)).fetchall()
    lessons = []
    for words, meaning, created_at, renew_by, fire_count, lesson_id in rows:
        lesson = {"words": words or None, "meaning": meaning, "at": created_at.isoformat().replace("+00:00", "Z")}
        if renew_by is not None:
            if for_prediction:
                lesson["lesson_id"] = lesson_id
            else:
                lesson.update(renew_by=renew_by.isoformat(), fire_count=fire_count)
        lessons.append(lesson)
    return lessons


def fire_lessons(conn, tenant_id: str, kind: str, lesson_ids: list[str]) -> None:
    """Count tracked lessons in a newly recorded prediction, in its transaction."""
    conn.execute("UPDATE lesson SET fire_count = fire_count + 1 "
                 "WHERE tenant_id = %s AND card_kind = %s AND id = ANY(%s) AND fire_count IS NOT NULL",
                 (tenant_id, kind, lesson_ids))


def kinds(conn, tenant_id: str, window_default: int = 30, percent_default: int = 95) -> list:
    """Each kind the store has seen an answer, an offer or a switch for:
    answers seen, agreement over the most recent window, and its state."""
    names = {r[0] for r in conn.execute("SELECT DISTINCT card_kind FROM prediction WHERE tenant_id = %s", (tenant_id,)).fetchall()}
    names |= {r[0] for r in conn.execute("SELECT kind FROM learning_kind WHERE tenant_id = %s", (tenant_id,)).fetchall()}
    out = []
    for kind in sorted(names):
        row = kind_row(conn, tenant_id, kind)
        window = (row[3] if row and row[3] else None) or window_default
        percent = (row[4] if row and row[4] else None) or percent_default
        seen, agreed, of, last = recent(conn, tenant_id, kind, window)
        predicted = conn.execute("SELECT count(*) FROM prediction WHERE tenant_id = %s AND card_kind = %s", (tenant_id, kind)).fetchone()[0]
        lead_answered = conn.execute("SELECT count(*) FROM prediction WHERE tenant_id = %s AND card_kind = %s AND answered_by = 'lead'",
                                     (tenant_id, kind)).fetchone()[0]
        out.append({"kind": kind, "label": label_of(kind), "state": row[0] if row else "learning", "never": NEVER.get(kind),
                    "answers_seen": seen, "predicted": predicted, "answered_by_lead": lead_answered,
                    "agreement": {"agreed": agreed, "of": of, "rate": round(agreed / of, 4) if of else None, "window": window,
                                  "needed_percent": percent, "basis": f"the lead's prediction matched the owner's answer in {agreed} of his last {of}"},
                    "eligible": NEVER.get(kind) is None and of >= window and agreed * 100 >= percent * of,
                    "offered_at": row[2].isoformat().replace("+00:00", "Z") if row and row[2] else None,
                    "switched_at": row[6].isoformat().replace("+00:00", "Z") if row and row[6] else None,
                    "last_answer_at": last.isoformat().replace("+00:00", "Z") if last else None})
    return out


def offer_text(kind: str, agreed: int, of: int, diffs: list, labels: dict) -> dict:
    """The offer card's words: the question, the pick and what was checked."""
    question = f"I matched your last {agreed} of {of} answers on '{label_of(kind)}'. Let me answer these myself?"
    if diffs:
        said = "; ".join(f"you chose {labels.get(d['yours'], d['yours'])} where I'd have said {labels.get(d['mine'], d['mine'])}" for d in diffs)
        checked = f"Where we differed lately: {said}."
    else:
        checked = f"We agreed on every one of your last {of} answers."
    return {"question": question[:200], "checked": checked[:300],
            "pick_why": "My answers have matched yours closely enough; you can turn this off again from the same place."[:200]}


def offer_key(kind: str, offers_before: int) -> str:
    """The lead adapter's key for the offer card: one per kind and offer, so
    a repeated offer is the same request."""
    return "ask/" + hashlib.sha256(f"learning|{kind}|{offers_before}".encode()).hexdigest()[:32]
