"""What a card that is not the owner's waits for, in one plain line, and who
moves it next (docs/sessions.md, "Command Center": `waits_for`, `mover`).

On 2 December 2026 the owner looked at his Board (40 cards under "Waiting on
something") and did not understand what they waited for: "Waiting for the
coordinator", "Something outside the shift", "The card keeper". Every card
the Command Center lists outside Needs you now carries:

    waits_for  one sentence: "Queued: starts when a ghost is free",
               "Waits for: <ticket>", "VECTOR is sorting this out"
    mover      who moves it next, one of MOVERS

Built from what the store already holds (a session's snapshot, a tracker
item's lane, a keeper's reading), with fixed words only: never a model's,
never a rule or label name. Standard library only.
"""

from __future__ import annotations

import re

# Who moves a card next. `founder` only ever in Needs you.
MOVERS = ("ghost", "reviewer", "queue", "ticket", "vector", "builder", "doctor", "schedule", "founder", "nobody")
MAX_CHARS = 160

_WAITS_ON = re.compile(r"waits on:?\s*(.+)", re.I)
_TICKET_LINE = re.compile(r"\bticket\s+([A-Z0-9]{1,12}-[0-9]{1,9})\s+done\b")
_ISSUE_LINE = re.compile(r"\b(?:issue|pr)\s+([A-Za-z0-9._-]{1,100}#[0-9]{1,9})\s+(?:closed|merged)\b")
_DATE_LINE = re.compile(r"\bdate\s+([0-9]{4}-[0-9]{2}-[0-9]{2})\b")
_PIN_LINE = re.compile(r"\bpin\s+([A-Za-z0-9._-]{1,60})\b")


def _clip(text: str) -> str:
    text = " ".join(str(text or "").replace("`", "").split())
    return text if len(text) <= MAX_CHARS else text[: MAX_CHARS - 1].rstrip() + "…"


def of_line(line: str | None) -> str:
    """A `waits-on:` line as people say it ("Waits for ACME-63 to be done")."""
    line = str(line or "")
    found = _TICKET_LINE.search(line)
    if found:
        return f"Waits for {found.group(1)} to be done"
    found = _ISSUE_LINE.search(line)
    if found:
        return f"Waits for {found.group(1)} to land"
    found = _DATE_LINE.search(line)
    if found:
        return f"Waits until {found.group(1)}"
    found = _PIN_LINE.search(line)
    if found:
        return f"Waits for the lab to run the new {found.group(1)}"
    if line.strip().startswith("owner-step"):
        return "Waits for a founder's step"
    return _clip(f"Waits for: {line.split(None, 1)[1] if len(line.split()) > 1 else line}")


def live(snapshot: dict, kind: str | None = None) -> tuple:
    """(waits_for, mover) for open work that is not waiting on a person."""
    snap = snapshot or {}
    actor, waiting, lane, phrase = snap.get("next_actor"), snap.get("waiting_on"), snap.get("lane"), str(snap.get("phrase") or "")
    if actor == "reviewer" or waiting == "reviewer":
        return "Waits for the reviewer", "reviewer"
    if actor == "quota" or waiting == "account_reset":
        return "Queued: starts when an account's usage resets", "queue"
    if waiting == "free_slot" or phrase.startswith("Queued"):
        return "Queued: starts when a ghost is free", "queue"
    if phrase.startswith("Split"):
        return "Waits for its parts to land", "ticket"
    if phrase.startswith("For a builder"):
        return "A builder takes it: it needs a file no ghost may change", "builder"
    found = _WAITS_ON.search(phrase)
    if found and phrase.startswith("Parked"):
        return _clip(of_line(found.group(1))), "ticket"
    if lane == "working" or actor == "ghost":
        return "A ghost is on it", "ghost"
    if kind == "schedule" or actor == "schedule":
        return "Runs by itself on its schedule", "schedule"
    plain = _clip(snap.get("plain") or "")
    return (plain or "Waits for its next step; the system takes it by itself"), "queue"


def other(card: dict, snapshot: dict | None = None) -> tuple:
    """(waits_for, mover) for a card on someone else's lane (`others`)."""
    snap = snapshot or {}
    if card.get("kind") == "failed_run":
        return "Keeps failing: the shift doctor finds the cause and files the fix", "doctor"
    if snap.get("triage_lane") == "lead":
        # A stopped ticket, or one held for a file VECTOR opens or re-scopes (decided 2026-12-02).
        return "VECTOR is sorting this out", "vector"
    if card.get("for") == "lead":
        return "VECTOR decides whether it goes ahead", "vector"
    if card.get("kind") == "stuck":
        return "Waits for the coordinator, who leads the builders", "builder"
    labels = set(card.get("labels") or [])
    if labels & {"lab", "infra"}:
        return "A builder with lab access takes it", "builder"
    return "A builder takes it: work on the engine or the lab", "builder"


def parked(line: str | None) -> tuple:
    """(waits_for, mover) for a card parked on a line code checks."""
    return _clip(of_line(line)), "ticket"


def not_yet(plain: str | None) -> tuple:
    """(waits_for, mover) for a card the keeper read as not yet."""
    text = _clip(re.sub(r"^Not yet:\s*", "", str(plain or ""), flags=re.I))
    return (f"Waits for: {text[0].lower() + text[1:]}" if text else "Waits for something to happen first"), "ticket"


GONE = ("Closed elsewhere: nothing waits on anyone", "nobody")


# -- which model (docs/sessions.md, "Which model") -------------------------------

_HARNESS = {"claude": "Claude Code", "gpt": "Codex", "lab": "OpenCode (the lab)"}
_FAMILY_WORDS = {"claude": "Claude", "gpt": "GPT", "lab": "the lab's model"}


def models_of(conn, tenant_id: str, session_ids: list) -> dict:
    """{session id: {writer, reviewer}} for these sessions, from what the store
    holds (docs/sessions.md, "Which model"): the latest attempt's writer (its
    names when the tick sent them, else its family and account), and the
    latest gate and second reviewer's verdicts (their model when sent)."""
    if not session_ids:
        return {}
    out: dict = {}
    for session_id, payload in conn.execute(
            "SELECT DISTINCT ON (session_id) session_id, payload FROM event WHERE tenant_id = %s AND session_id = ANY(%s) AND type = 'attempt.started' "
            "AND COALESCE(payload->>'mode', '') <> 'review' ORDER BY session_id, seq DESC", (tenant_id, list(session_ids))).fetchall():
        out.setdefault(session_id, {})["writer"] = writer_of(payload or {})
    for session_id, seat, payload in conn.execute(
            "SELECT DISTINCT ON (session_id, payload->>'reviewer') session_id, payload->>'reviewer', payload FROM event WHERE tenant_id = %s "
            "AND session_id = ANY(%s) AND type = 'review.verdict' AND payload->>'reviewer' IN ('gate', 'second') "
            "ORDER BY session_id, payload->>'reviewer', seq DESC", (tenant_id, list(session_ids))).fetchall():
        out.setdefault(session_id, {}).setdefault("reviewer", []).append(reviewer_of(seat, payload or {}))
    return out


# The engine's reason for its choice of writer (the Runs line's `why=`), in plain words.
WHY_WORDS = {"weights": "The company's share of work between the writers", "label": "A person chose the model with a label",
             "lore": "Lore, canon and art go to Claude", "second_try": "The first try failed, so the other writer tries once",
             "plan_room": "The preferred plan had no room in its window", "project": "The project's own setting",
             "only_ready": "The only writer ready"}


def why_words(code) -> str | None:
    """The engine's reason code in plain words; a lane's (`lane:<name>`,
    business.yml `writers.lanes`) names the kind of work."""
    code = str(code or "")
    found = re.fullmatch(r"lane:([a-z][a-z0-9_]{0,14})", code)
    if found:
        return f"This kind of work ({found.group(1).replace('_', ' ')}) goes to the writers that suit it"
    return WHY_WORDS.get(code)


def plan_words(plan) -> str | None:
    """A plan or account as people say it: the company's own display name
    passes as it is; a code from the Runs line (`claude-account-2`,
    `chatgpt-plan`, `lab-model`) in fixed words; an unknown code with its
    dashes taken out, never dropped."""
    if not isinstance(plan, str) or not plan.strip():
        return None
    found = re.fullmatch(r"claude-account-([0-9]{1,3})", plan)
    if found:
        return f"Claude, account {found.group(1)}"
    fixed = {"chatgpt-plan": "ChatGPT plan", "lab-model": "the lab's own model", "copilot-plan": "Copilot plan"}
    if plan in fixed:
        return fixed[plan]
    return plan.replace("-", " ") if re.fullmatch(r"[a-z0-9-]{1,60}", plan) else _clip(plan)


def writer_of(attempt: dict) -> dict:
    """Who writes a run, in names: the tick's `writer` when it sent one, else
    what an older line says (its family, and the account by its number)."""
    sent = attempt.get("writer") if isinstance(attempt.get("writer"), dict) else None
    if sent:
        out = {k: sent.get(k) for k in ("family", "model", "harness")}
        out["plan"] = plan_words(sent.get("plan"))
        # A reason code the store does not know is no reason (decided 2026-12-02).
        out["why"] = why_words(sent.get("why"))
        return out
    family = attempt.get("family") if attempt.get("family") in _HARNESS else "claude"
    account = attempt.get("account")
    plan = (f"Claude, account {account}" if family == "claude" and account else "ChatGPT plan" if family == "gpt"
            else "the lab's own model" if family == "lab" else None)
    return {"family": family, "model": _FAMILY_WORDS[family], "harness": _HARNESS[family], "plan": plan, "why": None}


def reviewer_of(seat: str, verdict: dict) -> dict:
    """One reviewer of a change: which seat, and its model when sent."""
    model = verdict.get("model") if isinstance(verdict.get("model"), str) else None
    family = "claude" if seat == "second" else ("gpt" if model and model.lower().startswith("gpt") else "claude" if model and "claude" in model.lower()
                                               else "lab" if model else None)
    return {"seat": seat, "family": family, "model": model}


def job_model(definition: dict, last: dict | None) -> dict:
    """A scheduled job's model and what it runs on (`plan`, `lab`, `frontier`)."""
    tier = (definition or {}).get("model_tier") or "subscription"
    model = ((last or {}).get("detail") or {}).get("model") if isinstance((last or {}).get("detail"), dict) else None
    return {"model": model or (definition or {}).get("model"), "runs_on": {"local": "lab", "frontier": "frontier"}.get(tier, "plan")}
