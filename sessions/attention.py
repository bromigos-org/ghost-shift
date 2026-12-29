"""What reaches the owner, and in what shape (docs/sessions.md, "Notices",
"Cards" and "Purpose").

Three things, each from facts the store already holds:

- **When a session may notify.** A session tells the owner only when it is
  finished, has failed, or asks him something. "Started", "queued", "still
  running" and a parent waiting on a child it started never do. The same
  failure again is one card that says how many times it happened. The store's
  notifier (sessions.py `NoticeMaker`) asks the functions here.
- **The card.** Every card that asks the owner something has one shape, in
  plain words: what it is, why him, what was checked, the pick and its
  reason, then the choices (docs/ticket-style.md).
- **The purpose line.** Each piece of work carries a goal and a state of at
  most six words each and a stage (10, 25, 50, 75, 90, 100) that facts cap:
  no pull request, never past 75; not merged, never 100. The store writes the
  facts' own words on every change; the lead may replace the words with a
  local model's (one call when the state changes), never the cap.

Standard library only; sessions.py and overview.py import it.
"""

from __future__ import annotations

import re
from datetime import datetime

import waitwords

STAGES = (10, 25, 50, 75, 90, 100)
# The kinds of session that are work toward a result, so have a purpose line.
PURPOSE_KINDS = ("fleet_task", "review", "machine_job", "interactive")
# Events that change a session's facts, and those that change its state (the
# words are due again after one of these).
FACT_TYPES = ("state.changed", "attempt.started", "attempt.finished", "pr.opened", "pr.merged", "pr.closed", "contract.recorded", "review.verdict")
STATE_TYPES = ("state.changed", "pr.opened", "pr.merged", "pr.closed")
MAX_WORDS, MAX_CHARS = 6, 40

# Waits nobody needs to hear about: a free slot, the reviewer, an account's
# reset, a ghost or a scheduled time. A session in one of these never asks.
QUIET_WAITS = ("free_slot", "reviewer", "account_reset", "ghost", "schedule")
QUIET_ACTORS = ("ghost", "reviewer", "planner", "schedule", "quota")

_ID_LIKE = re.compile(r"`|[<>{}\\]|\b(?:ses|req|evt|wrk|att|cho|tnt)_[0-9a-z]{6,}|\bGS-[0-9]+\b|\bQ-[0-9]+\b|\b[A-Z]{2,10}-[0-9]+\b|#[0-9]+|"
                      r"\b[a-z0-9]+_[a-z0-9_]+\b|\b[\w.-]+/[\w./-]+|\b[\w-]+\.(?:py|rs|ts|js|md|yml|yaml|json|sql|sh|toml)\b")


# ------------------------------------------------------------------ notices

# The lanes of a stop that needs a person: the owner's (`needs_you`) and the
# one triage made someone else's (`lead`: VECTOR's or the coordinator's, never
# under the owner's Needs you; the feed's lane since 2026-12-03).
STOP_LANES = ("needs_you", "lead")


def asks_a_person(payload: dict) -> bool:
    """A state that needs a person: the Needs you lane or the lead's,
    waiting on nobody but a person. Every other state (working, queued,
    waiting for the reviewer, an account or a free slot) tells nobody
    anything."""
    payload = payload or {}
    return (payload.get("lane") in STOP_LANES and payload.get("waiting_on") not in QUIET_WAITS
            and payload.get("next_actor") not in QUIET_ACTORS)


def fingerprint(payload: dict) -> str:
    """The failure's reason, as a key: its plain sentence (else its phrase)
    with numbers left out, so "sent back 2 times" and "sent back 3 times"
    are one failure that happened again."""
    payload = payload or {}
    text = payload.get("plain") or payload.get("phrase") or ""
    return re.sub(r"[0-9]+", "#", " ".join(str(text).lower().split()))[:200]


def times_seen(conn, tenant_id: str, session_id: str, upto_seq: int, key: str) -> int:
    """How many times this session asked a person for the same reason, up to
    and including `upto_seq` (each time it came back to that state is one
    `state.changed`; the store never writes a state twice in a row)."""
    rows = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'state.changed' AND seq <= %s "
                        "AND payload->>'lane' IN ('needs_you', 'lead')", (tenant_id, session_id, upto_seq)).fetchall()
    return sum(1 for (payload,) in rows if asks_a_person(payload or {}) and fingerprint(payload or {}) == key)


def waits_on_own_child(conn, tenant_id: str, session_id: str) -> bool:
    """A parent that only waits on a session it started is not stuck: the
    child's own result is what anyone hears about. A take of its wheel is
    not such a child (docs/sessions.md, "The wheel", "Lineage"): a person
    opened it, the ghost does not wait on it, and its stops still reach the
    owners as before."""
    return conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND parent_session_id = %s AND closed_at IS NULL "
                        "AND (anchor IS NULL OR anchor NOT LIKE 'wheel:%%') LIMIT 1",
                        (tenant_id, session_id)).fetchone() is not None


# -------------------------------------------------------------------- facts

def facts_of(conn, tenant_id: str, session_id: str) -> dict:
    """What happened in a session, counted from its log: the work starts
    (reviews not counted), the reviewer's send-backs, the checks' failures,
    approvals, and whether a change was pushed (a pull request), merged or
    closed."""
    row = conn.execute(
        "SELECT count(*) FILTER (WHERE type = 'attempt.started' AND COALESCE(payload->>'mode', '') <> 'review'), "
        "count(*) FILTER (WHERE type = 'review.verdict' AND payload->>'verdict' = 'request_changes' AND COALESCE(payload->>'reviewer', '') <> 'checks'), "
        "count(*) FILTER (WHERE type = 'review.verdict' AND payload->>'verdict' = 'request_changes' AND payload->>'reviewer' = 'checks'), "
        "count(*) FILTER (WHERE type = 'review.verdict' AND payload->>'verdict' = 'approve'), "
        "COALESCE(bool_or(type = 'pr.opened'), false), COALESCE(bool_or(type = 'pr.merged'), false), COALESCE(bool_or(type = 'pr.closed'), false), "
        "COALESCE(bool_or(type = 'contract.recorded'), false) FROM event WHERE tenant_id = %s AND session_id = %s", (tenant_id, session_id)).fetchone()
    return {"attempts": row[0], "sent_back": row[1], "checks_failed": row[2], "approved": row[3], "pushed": row[4], "merged": row[5],
            "closed": row[6] and not row[5], "planned": row[7]}


def stage_cap(facts: dict) -> int:
    """The highest stage the facts allow: no change pushed, 75; pushed and
    not merged, 90; merged, 100."""
    if facts.get("merged"):
        return 100
    return 90 if facts.get("pushed") else 75


def fact_stage(facts: dict) -> int:
    """The stage the facts alone show: asked 10, planned 25, being built 50,
    pushed 75, pushed and approved 90, merged 100."""
    if facts.get("merged"):
        return 100
    if facts.get("pushed"):
        return 90 if facts.get("approved") else 75
    if facts.get("attempts"):
        return 50
    return 25 if facts.get("planned") else 10


def fact_state(snapshot: dict, facts: dict) -> str:
    """Where it stands, in at most six everyday words, from the lane."""
    snapshot = snapshot or {}
    lane, waiting = snapshot.get("lane"), snapshot.get("waiting_on")
    if facts.get("merged"):
        return "Merged."
    if facts.get("closed"):
        return "Closed without merging."
    if lane == "done":
        # Closed some other way than a ghost's merge (docs/sessions.md, "Closed without the ghost").
        phrase = str(snapshot.get("phrase") or "")
        return {"Closed: a duplicate": "Closed as a duplicate.", "Closed: not planned": "Closed, not planned."}.get(phrase, "Closed, done elsewhere.")
    if lane in STOP_LANES:
        if lane == "needs_you" and snapshot.get("owner_level") is not False:
            return "Waiting for your decision."
        if snapshot.get("triage_lane") == "lead":
            held = waitwords.held(snapshot)
            return f"{held[0]}." if held else "VECTOR is sorting this out."
        return "Waiting for the coordinator."
    if lane == "proposed":
        return "Proposed, waiting for a yes."
    if waiting == "free_slot":
        return "Queued for a free ghost."
    if waiting == "account_reset":
        return "Queued until an account resets."
    if waiting == "reviewer" or snapshot.get("next_actor") == "reviewer":
        return "Waiting for the reviewer."
    if facts.get("pushed"):
        return "Pull request open, being checked."
    if lane == "working" or facts.get("attempts"):
        return "A ghost is writing it."
    return "Not started yet."


def goal_of(title: str | None) -> str:
    """The goal from the title alone, at most six words (the lead's words
    replace it when it can make a better one)."""
    words = " ".join(str(title or "").replace("`", "").split()).split(" ")
    words = [w for w in words if w][:MAX_WORDS]
    text = " ".join(words)
    while len(text) > MAX_CHARS and len(words) > 1:
        words = words[:-1]
        text = " ".join(words)
    return text[:MAX_CHARS]


def short_words(text) -> str | None:
    """One goal or state as the purpose line may show it: one line, at most
    six words and forty characters, no ids, paths or code. None otherwise."""
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if not text or len(text) > MAX_CHARS or len(text.split(" ")) > MAX_WORDS or _ID_LIKE.search(text):
        return None
    return text


def refresh(conn, tenant_id: str, session_id: str, event_type: str, seq: int, now: datetime, jsonb) -> None:
    """After an event that changes a session's facts: its purpose line from
    the facts, keeping the lead's goal. A new state makes the words due again
    (`state_seq`), so the lead's next pass rewrites them."""
    row = conn.execute("SELECT s.kind, s.snapshot, s.purpose, w.title FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                       "WHERE s.tenant_id = %s AND s.id = %s", (tenant_id, session_id)).fetchone()
    if row is None or row[0] not in PURPOSE_KINDS:
        return
    kind, snapshot, before, title = row
    before = before or {}
    facts = facts_of(conn, tenant_id, session_id)
    cap = stage_cap(facts)
    state_seq = seq if event_type in STATE_TYPES else before.get("state_seq", seq)
    kept_goal = before.get("goal") if before.get("goal_by") == "model" else None
    purpose = {
        "goal": kept_goal or goal_of(title), "goal_by": "model" if kept_goal else "facts",
        "state": fact_state(snapshot, facts), "stage": fact_stage(facts), "cap": cap, "by": "facts",
        "state_seq": state_seq, "words_seq": before.get("words_seq"), "facts": facts, "updated_at": now.isoformat().replace("+00:00", "Z"),
    }
    if before.get("by") == "model" and before.get("words_seq") == state_seq:
        # The same state the lead already put in words: keep its words, re-cap its stage.
        purpose.update(state=before.get("state"), stage=min(before.get("stage") or purpose["stage"], cap), by="model")
    conn.execute("UPDATE session SET purpose = %s WHERE tenant_id = %s AND id = %s", (jsonb(purpose), tenant_id, session_id))


def public(purpose, lead: str = "VECTOR") -> dict | None:
    """The purpose line as every screen reads it."""
    if not isinstance(purpose, dict) or not purpose.get("goal"):
        return None
    state = purpose.get("state")
    if lead != "VECTOR" and purpose.get("by") == "facts" and isinstance(state, str) and state.startswith("VECTOR is sorting"):
        # The facts' fixed words were stored with the cast's name; read them with this tenant's lead (P1-7).
        state = lead + state[len("VECTOR"):]
    return {"goal": purpose.get("goal"), "state": state, "stage": purpose.get("stage"), "by": purpose.get("by"),
            "updated_at": purpose.get("updated_at")}


DUE_SQL = ("SELECT s.id, s.short_id, s.kind, w.title, w.goal_quote, s.snapshot, s.purpose FROM session s "
           "JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
           "WHERE s.tenant_id = %s AND s.purpose IS NOT NULL AND s.updated_at >= %s "
           "AND (s.purpose->>'words_seq' IS NULL OR (s.purpose->>'words_seq')::bigint < (s.purpose->>'state_seq')::bigint) "
           "ORDER BY s.updated_at DESC LIMIT %s")


def due_item(row) -> dict:
    """One session whose words are due, as the lead reads it: the facts and
    the words it may build on. Titles and quotes are other people's text."""
    session_id, short, kind, title, quote, snapshot, purpose = row
    snapshot, purpose = snapshot or {}, purpose or {}
    return {"session_id": session_id, "short_id": f"GS-{short}", "kind": kind, "title": title, "goal_quote": quote,
            "plain": snapshot.get("plain"), "lane": snapshot.get("lane"), "source_seq": purpose.get("state_seq"), "cap": purpose.get("cap"),
            "stage": purpose.get("stage"), "facts": purpose.get("facts") or {},
            "previous": {"goal": purpose.get("goal"), "state": purpose.get("state")} if purpose.get("goal_by") == "model" else None}


def take_words(conn, tenant_id: str, data: dict, now: datetime, jsonb) -> tuple:
    """The lead's words for one session's purpose: (status, body). Taken only
    for the state they were made for; the stage is capped by the facts."""
    row = conn.execute("SELECT purpose FROM session WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant_id, data["session_id"])).fetchone()
    if row is None or not row[0]:
        return 404, None
    purpose = dict(row[0])
    if data["source_seq"] != purpose.get("state_seq"):
        return 409, {"code": "stale", "state_seq": purpose.get("state_seq")}
    goal, state = short_words(data["goal"]), short_words(data["state"])
    if goal is None or state is None:
        return 400, {"code": "words_not_valid"}
    if data["stage"] not in STAGES:
        return 400, {"code": "stage_not_valid"}
    stage = min(data["stage"], purpose.get("cap") or 75)
    purpose.update(goal=goal, goal_by="model", state=state, stage=stage, by="model", words_seq=data["source_seq"],
                   updated_at=now.isoformat().replace("+00:00", "Z"))
    conn.execute("UPDATE session SET purpose = %s WHERE tenant_id = %s AND id = %s", (jsonb(purpose), tenant_id, data["session_id"]))
    return 200, {"status": "taken", "stage": stage, "capped": stage != data["stage"]}


# -------------------------------------------------------------------- cards

CATEGORY_WORDS = {"direction": "a direction", "clarify": "a question", "priority": "a priority", "design": "a design call", "money": "money",
                  "arming": "arming", "funds": "funds", "legal": "legal terms", "secret": "a secret", "send_as_person": "sending in your name"}
RESERVED = ("money", "arming", "funds", "legal", "secret", "send_as_person")


def _clip(text, limit: int) -> str | None:
    text = " ".join(str(text or "").split())
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def checked_line(facts: dict) -> str | None:
    """What was tried and checked, in one sentence, from the counts."""
    facts = facts or {}
    parts = []

    def times(n: int) -> str:
        return "once" if n == 1 else f"{n} times"

    if facts.get("attempts"):
        parts.append(f"a ghost tried {times(facts['attempts'])}")
    if facts.get("sent_back"):
        parts.append(f"the reviewer sent it back {times(facts['sent_back'])}")
    if facts.get("checks_failed"):
        parts.append(f"the checks failed {times(facts['checks_failed'])}")
    if facts.get("approved"):
        parts.append(f"the reviewer approved it {times(facts['approved'])}")
    if facts.get("pushed"):
        parts.append("its pull request is open")
    if not parts:
        return None
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."


def card_for_request(row: dict, lead: str = "VECTOR") -> dict:
    """A request as one card: What it is, Why you, What was checked, My pick
    (with its reason), then the choices. Other people's words stay data."""
    category = row.get("category")
    options = row.get("options") or []
    if category in RESERVED:
        why_you = f"Only you decide {CATEGORY_WORDS[category]}: nobody else may answer this."
    elif row.get("schedule"):
        why_you = "A scheduled job changes only with your yes."
    else:
        why_you = _clip(row.get("why"), 300) or f"It needs {CATEGORY_WORDS.get(category, 'a question')} from you to go on."
    pick = None
    chosen = next((o for o in options if o.get("id") == row.get("recommendation")), None)
    if chosen is not None:
        # Whose pick it is (decided 2026-12-02): the ghost that asked, never VECTOR's unless VECTOR decided.
        pick = {"choice": chosen.get("id"), "label": chosen.get("label"), "why": _clip(row.get("pick_why"), 200), "by": "ghost",
                "by_words": "The ghost's own pick"}
        if row.get("ticket"):
            # A founder question is the lead's: its recommendation is VECTOR's, never an answer.
            pick.update(by="vector", by_words=f"{lead} recommends")
    card = {"what": _clip(row.get("scope"), 200) or _clip(row.get("question"), 200), "why_you": why_you, "checked": _clip(row.get("checked"), 300),
            "pick": pick, "choices": [{"id": o.get("id"), "label": o.get("label"), "does": o.get("effect"), "kind": o.get("kind")} for o in options],
            # What to look at before answering, drawn inside the card above the choices (docs/sessions.md, "What to look at").
            "look": row.get("look") or []}
    if row.get("ticket"):
        # A founder question about a tracker item (docs/lead.md, "Questions for the founders"): several choices may
        # be ticked when `multi`; "Other" takes the person's own words; the item it is about, with its link.
        card.update(multi=bool(row.get("multi")), ticket=row["ticket"])
    return card


_WHY_YOU = "Whether to spend more tries on it, hand it over or drop it is your call."


def decided_card(question: str, options: list, choice: str, why: str | None, lead: str = "VECTOR") -> dict:
    """VECTOR's own decision on a ghost's question, as a card an owner can
    overrule (docs/sessions.md, "The lead answers"): what it decided and
    why, and the other options as the choices."""
    chosen = next((o for o in options or [] if isinstance(o, dict) and o.get("id") == choice), {})
    return {"what": _clip(question, 200), "why_you": f"{lead} decided this one; you can overrule it.",
            "decided": {"choice": choice, "label": chosen.get("label"), "why": _clip(why, 280), "by": "vector",
                        "line": _clip(f"{lead} decided: {chosen.get('label') or choice}, because {why or 'it keeps the ticket smallest'}", 300)},
            "checked": None, "pick": None,
            "choices": [{"id": o.get("id"), "label": o.get("label"), "does": o.get("effect"), "kind": "overrule"}
                        for o in options or [] if isinstance(o, dict) and o.get("id") != choice]}


def card_for_session(snapshot: dict, purpose: dict | None, lead: str = "VECTOR") -> dict | None:
    """A session that asks a choice as one card, or None when it asks
    nothing. The pick is the writer's (`ask.pick`), never a model's guess."""
    snapshot = snapshot or {}
    ask = snapshot.get("ask")
    if not isinstance(ask, dict) or not ask.get("choices"):
        return None
    choices = ask["choices"]
    pick = None
    wanted = (ask.get("pick") or {}) if isinstance(ask.get("pick"), dict) else {}
    chosen = next((c for c in choices if c.get("id") == wanted.get("choice")), None)
    if chosen is not None:
        pick = {"choice": chosen.get("id"), "label": chosen.get("label"), "why": _clip(wanted.get("why"), 200)}
    held = waitwords.held(snapshot)
    why_you = (_WHY_YOU if snapshot.get("owner_level") is not False else
               f"{held[1].replace('VECTOR', lead) if held else f'{lead} is sorting this out'}; you see it for information."
               if snapshot.get("triage_lane") == "lead" else "The coordinator decides this one; you see it for information.")
    return {"what": _clip(snapshot.get("plain"), 200) or _clip(ask.get("question"), 200), "why_you": why_you,
            "checked": checked_line((purpose or {}).get("facts") or {}), "pick": pick,
            "choices": [{"id": c.get("id"), "label": c.get("label"), "does": c.get("does"), "kind": c.get("kind")} for c in choices]}
