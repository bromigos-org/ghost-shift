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

import os
import re

# Who moves a card next. `founder` only ever in Needs you.
MOVERS = ("ghost", "reviewer", "queue", "ticket", "vector", "builder", "doctor", "schedule", "founder", "nobody")
MAX_CHARS = 160

_WAITS_ON = re.compile(r"waits on:?\s*(.+)", re.I)
_TICKET_LINE = re.compile(r"\bticket\s+([A-Z0-9]{1,12}-[0-9]{1,9})\s+done\b")
_ISSUE_LINE = re.compile(r"\b(?:issue|pr)\s+([A-Za-z0-9._-]{1,100}#[0-9]{1,9})\s+(?:closed|merged)\b")
_DATE_LINE = re.compile(r"\bdate\s+([0-9]{4}-[0-9]{2}-[0-9]{2})\b")
_PIN_LINE = re.compile(r"\bpin\s+([A-Za-z0-9._-]{1,60})\b")


# The business's own name for its lead (P1-7, docs/ghosts.md "The lead's name"). The store's
# image carries the control repository's business.yml and ghosts.yml beside this file
# (sessions/Dockerfile); its `names.vector` renames the lead for that one business's tenant
# (Bromigos: "Lead · Sam"). Every other tenant keeps the cast's "VECTOR": another company's
# agent and its name are its own. No file, or no name: "VECTOR" everywhere, as before.
_HERE = os.path.dirname(os.path.abspath(__file__))
BUSINESS_FILES = (os.path.join(_HERE, "this-business.yml"), os.path.join(_HERE, "this-ghosts.yml"))
LEAD = "VECTOR"
_LEAD_NAMES: dict | None = None
_NAME = re.compile(r"[A-Z][A-Za-z]{0,20}")


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read(64 * 1024)
    except OSError:
        return ""


def parse_lead_name(business_text: str, ghosts_text: str) -> tuple:
    """(tenant slug, the lead's name) from business.yml's `business` and ghosts.yml's
    `names.vector` (block or flow form), or (slug or None, None)."""
    found = re.search(r"^business:[ \t]*[\"']?([A-Za-z0-9][A-Za-z0-9 _-]{0,62}?)[\"']?[ \t]*(?:#.*)?$", business_text or "", re.M)
    slug = found.group(1).strip().lower() if found else None
    name, inside = None, False
    for line in (ghosts_text or "").splitlines():
        bare = line.split("#", 1)[0].rstrip()
        if not bare.strip():
            continue
        flow = re.match(r"^names:\s*\{(.*)\}\s*$", bare)
        if flow:
            hit = re.search(r"(?:^|,)\s*vector\s*:\s*([A-Za-z]+)\s*(?:,|$)", flow.group(1))
            name = hit.group(1) if hit else None
            break
        if re.match(r"^names:\s*$", bare):
            inside = True
            continue
        if inside:
            if not line[:1].isspace():
                break
            hit = re.match(r"^\s+vector\s*:\s*([A-Za-z]+)\s*$", bare)
            if hit:
                name = hit.group(1)
    return slug, (name if name and _NAME.fullmatch(name) and name != LEAD else None)


def lead_names(files: tuple = BUSINESS_FILES) -> dict:
    """{tenant slug: the lead's name} for the one business whose files the image carries."""
    global _LEAD_NAMES
    if _LEAD_NAMES is None or files is not BUSINESS_FILES:
        slug, name = parse_lead_name(_read(files[0]), _read(files[1]))
        found = {slug: name} if slug and name else {}
        if files is not BUSINESS_FILES:
            return found
        _LEAD_NAMES = found
    return _LEAD_NAMES


def lead_callsign(slug: str | None) -> str | None:
    """"Lead · Sam" for a tenant that renamed its lead, else None (the cast's own stands)."""
    name = lead_names().get(str(slug or "").lower())
    return f"Lead · {name}" if name else None


def lead_words(slug: str | None) -> str:
    """Who the lead is in a sentence: "Lead · Sam" for a tenant that named it, else "VECTOR"."""
    return lead_callsign(slug) or LEAD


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


BUILDER_ON = "A builder is on it"
REVIEWER_OUT = ("Waiting for a second company's review", "Waiting for a reviewer")


def live(snapshot: dict, kind: str | None = None) -> tuple:
    """(waits_for, mover) for open work that is not waiting on a person."""
    snap = snapshot or {}
    if snap.get("builder"):
        # A builder's own session (docs/sessions.md, "VECTOR's builders"): what it does now, in its host's words.
        return _clip(snap.get("plain") or snap.get("phrase") or BUILDER_ON), "builder"
    actor, waiting, lane, phrase = snap.get("next_actor"), snap.get("waiting_on"), snap.get("lane"), str(snap.get("phrase") or "")
    if actor == "reviewer" or waiting == "reviewer":
        # Whose plan is used up and until when, where the card's own line says so (agentlib/spentplans.py `plain`).
        plain = _clip(snap.get("plain") or "")
        return (plain.rstrip(".") if plain.startswith(REVIEWER_OUT) else "Waits for the reviewer"), "reviewer"
    if actor == "quota" or waiting == "account_reset":
        # The card's own line names when it resumes, from the account's reading.
        plain = _clip(snap.get("plain") or "")
        if plain.startswith("Waiting for the limit to reset"):
            return plain.rstrip("."), "queue"
        return "Queued: starts when an account's usage resets", "queue"
    if waiting == "free_slot" or phrase.startswith("Queued"):
        return "Queued: starts when a ghost is free", "queue"
    if phrase.startswith("Split"):
        return "Waits for its parts to land", "ticket"
    if phrase.startswith("For a builder"):
        return "A builder takes it: it needs a file a ghost cannot open", "builder"
    found = _WAITS_ON.search(phrase)
    if found and phrase.startswith("Parked"):
        return _clip(of_line(found.group(1))), "ticket"
    if lane == "working" or actor == "ghost":
        return "A ghost is on it", "ghost"
    if kind == "schedule" or actor == "schedule":
        return "Runs by itself on its schedule", "schedule"
    plain = _clip(snap.get("plain") or "")
    return (plain or "Waits for its next step; the system takes it by itself"), "queue"


_HELD = re.compile(r"\A(Held back until [^.]{1,60}? [AP]M) after [^.]{1,40}, then VECTOR decides\.|\A(It waits for the answer to the question its ghost asked)\."
                   r"|\A(It waits for the owner): only they answer Q-[0-9]{1,16}\.")


def held(snapshot: dict | None) -> tuple | None:
    """(the short words, the whole sentence) of a stopped ticket nobody reads now, from the tick's own line on it
    (scripts/agentlib/feed.py `held_words`); None: VECTOR has it."""
    found = _HELD.match(str((snapshot or {}).get("plain") or ""))
    return (next(g for g in found.groups() if g), found.group(0).rstrip(".")) if found else None


def other(card: dict, snapshot: dict | None = None, lead: str = LEAD) -> tuple:
    """(waits_for, mover) for a card on someone else's lane (`others`). `lead`: the
    tenant's lead in words (`lead_words`)."""
    snap = snapshot or {}
    if card.get("kind") == "failed_run":
        return "Keeps failing: the shift doctor finds the cause and files the fix", "doctor"
    if snap.get("triage_lane") == "lead":
        # A stopped ticket, or one held for a file VECTOR opens or re-scopes (decided 2026-12-02).
        if held(snap):
            return _clip(held(snap)[1].replace("VECTOR", lead)), "founder" if held(snap)[0] == "It waits for the owner" else "vector"
        return f"{lead} is sorting this out", "vector"
    if card.get("for") == "lead":
        return f"{lead} decides whether it goes ahead", "vector"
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


_REVIEWER_FAMILIES = (("gpt", re.compile(r"^(?:openai/|copilot-)?(?:gpt-|chatgpt-|codex|o[0-9])", re.I)),
                      ("claude", re.compile(r"^(?:anthropic/|copilot-)?claude", re.I)),
                      ("gemini", re.compile(r"^(?:google/|gemini/|copilot-)?gemini", re.I)))


def reviewer_of(seat: str, verdict: dict) -> dict:
    """One reviewer of a change: which seat, and its model when sent. The
    family is the model's, by its name as the engine reads it (agentlib/verdict.py
    `model_family`): GPT, Claude, Gemini, else the lab's own. Only a second
    verdict that names no model is Claude's: the old tool-free Claude job,
    which never wrote one. Until 2026-12-16 every second seat said Claude,
    also when its verdict named the gateway's GPT."""
    model = verdict.get("model") if isinstance(verdict.get("model"), str) and verdict.get("model") else None
    if model is None:
        family = "claude" if seat == "second" else None
    else:
        family = next((name for name, rule in _REVIEWER_FAMILIES if rule.match(model)), "lab")
    return {"seat": seat, "family": family, "model": model}


def job_model(definition: dict, last: dict | None) -> dict:
    """A scheduled job's model and what it runs on (`plan`, `lab`, `frontier`)."""
    tier = (definition or {}).get("model_tier") or "subscription"
    model = ((last or {}).get("detail") or {}).get("model") if isinstance((last or {}).get("detail"), dict) else None
    return {"model": model or (definition or {}).get("model"), "runs_on": {"local": "lab", "frontier": "frontier"}.get(tier, "plan")}
