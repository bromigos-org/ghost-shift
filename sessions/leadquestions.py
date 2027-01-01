"""One company's lead asks another's for a fact (docs/lead-questions.md,
decided on 2026-12-22; migration 125).

A fact is typed: a commit, a time, a number, yes or no. No free text crosses,
in either direction. Each company's lead keeps a fact sheet in its own space
(`POST /v1/leads/facts`); the store answers a question from it
(`POST /v1/leads/questions`), and no model and no other lead sees the question.
Only an owner of the answering company, signed in as themselves, says which
company may ask and for what (`PUT /v1/t/{t}/lead-questions`).

A question is written on each side in a transaction of that side's own, under
its own row-level security: `ask` in the asking company, `give` in the
answering one, `end` in the asking one. The asking company's key and what it
asked for never leave it; the other side sees a random id.

Off without `lead_questions` in the store's configuration: every route is 404.
Standard library only.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

FACTS = ("engine", "fleet", "flow")
DRIVERS = ("heartbeat", "schedule", "event")
FLOW = ("started", "merged", "stuck", "blocked")
SPANS = ("today", "week")
MOST = 9999
STALE = timedelta(hours=2)
AHEAD = timedelta(minutes=5)
A_DAY = 20                      # what one company gives another in 24 hours
ASKED_A_DAY = 60                # what one company may ask in 24 hours, of every other together and refused ones too: past it no record is made
SHOWN = 100
NO_COMPANY = ("sandbox", "personal")          # the names the lab gives a space that is no company: a test's, and one person's own
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_TIME_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_KEY_RE = re.compile(r"[0-9a-f]{32}")
_COMPANY_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_DIRECTION_RE = re.compile(r"dir_[0-9a-hjkmnp-tv-z]{26}")
_CARD_RE = re.compile(r"GS-[1-9][0-9]{0,15}")


def check_config(data) -> tuple:
    """`lead_questions` of the store's configuration: `{"companies": [two or more
    slugs]}`. Being on it shares nothing: it only lets their owners. ValueError otherwise."""
    companies = data.get("companies") if isinstance(data, dict) and set(data) == {"companies"} else None
    if not isinstance(companies, list) or len(companies) < 2 or not all(isinstance(c, str) and _COMPANY_RE.fullmatch(c) for c in companies) \
            or len(set(companies)) != len(companies) or any(c.split("-")[0] in NO_COMPANY for c in companies):
        raise ValueError("`lead_questions` is {\"companies\": [two or more different companies of this store, no sandbox and no personal space]}")
    return tuple(companies)


def _now() -> datetime:
    """The time, asked for once the company's lock is held: what waited for it is judged by when its turn came."""
    return datetime.now(timezone.utc)


def _iso(moment) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(moment, datetime) else None


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _count(value) -> bool:
    return type(value) is int and 0 <= value <= MOST


# Each fact's fields, and what each may be. A value may be null, not known; `flow`'s counts are in their own two spans.
SHAPES = {
    "engine": {"commit": lambda v: isinstance(v, str) and _COMMIT_RE.fullmatch(v), "taken_at": _time},
    "fleet": {"on": lambda v: type(v) is bool, "tick_at": _time, "driver": lambda v: isinstance(v, str) and v in DRIVERS},
    "flow": {name: lambda v: isinstance(v, dict) and set(v) == set(SPANS) and all(n is None or _count(n) for n in v.values()) for name in FLOW},
}


def check_sheet(data, now: datetime) -> tuple | None:
    """(facts, read_at) of a fact sheet, or None: every fact with exactly its fields, each its type or null."""
    if not isinstance(data, dict) or set(data) != {"schema", "read_at", "facts"} or type(data["schema"]) is not int or data["schema"] != 1:
        return None
    facts, read_at = data["facts"], _time(data["read_at"])
    if read_at is None or read_at > now + AHEAD or not isinstance(facts, dict) or set(facts) != set(FACTS):
        return None
    for name, shape in SHAPES.items():
        fact = facts[name]
        if not isinstance(fact, dict) or set(fact) != set(shape) or not all(value is None and name != "flow" or shape[key](value) for key, value in fact.items()):
            return None
    return facts, read_at


def _facts(value, least: int) -> list | None:
    """The names, in the list's own order, or None: how they were ordered says nothing to the other side."""
    if not isinstance(value, list) or not least <= len(value) <= len(FACTS) or not all(isinstance(f, str) and f in FACTS for f in value) or len(set(value)) != len(value):
        return None
    return [name for name in FACTS if name in value]


def check_question(data) -> dict | None:
    if not isinstance(data, dict) or set(data) != {"schema", "key", "to", "facts", "origin"} or type(data["schema"]) is not int or data["schema"] != 1:
        return None
    origin, facts = data["origin"], _facts(data["facts"], 1)
    if (facts is None or not isinstance(data["key"], str) or not _KEY_RE.fullmatch(data["key"]) or not isinstance(data["to"], str) or not _COMPANY_RE.fullmatch(data["to"])
            or not isinstance(origin, dict)):
        return None
    if set(origin) == {"kind", "direction"} and origin["kind"] == "owner" and isinstance(origin["direction"], str) and _DIRECTION_RE.fullmatch(origin["direction"]):
        ref = origin["direction"]
    elif set(origin) == {"kind", "card"} and origin["kind"] == "card" and isinstance(origin["card"], str) and _CARD_RE.fullmatch(origin["card"]):
        ref = origin["card"]
    else:
        return None
    return {"key": data["key"], "to": data["to"], "facts": facts, "origin_kind": origin["kind"], "origin_ref": ref}


def check_switch(data) -> tuple | None:
    """(company, facts, what they were) an owner allows; an empty list takes it back."""
    if not isinstance(data, dict) or set(data) != {"schema", "company", "facts", "was"} or type(data["schema"]) is not int or data["schema"] != 1 \
            or not isinstance(data["company"], str) or not _COMPANY_RE.fullmatch(data["company"]):
        return None
    facts, was = _facts(data["facts"], 0), _facts(data["was"], 0)
    return None if facts is None or was is None else (data["company"], facts, was)


# --- in one company's own space: `conn` is in a transaction under its identity ---

def _lock(conn, tenant_id: str) -> None:
    conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant_id,))


def keep_sheet(conn, tenant_id: str, facts: dict, read_at: datetime, now: datetime) -> bool:
    """The company's sheet, whole. False when a newer one is there."""
    from psycopg.types.json import Jsonb

    return conn.execute("INSERT INTO lead_facts (tenant_id, facts, read_at, updated_at) VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id) DO UPDATE "
                        "SET facts = EXCLUDED.facts, read_at = EXCLUDED.read_at, updated_at = EXCLUDED.updated_at WHERE lead_facts.read_at <= EXCLUDED.read_at "
                        "RETURNING 1", (tenant_id, Jsonb(facts), read_at, now)).fetchone() is not None


def switch(conn, tenant_id: str, company: str, facts: list, was: list, sub: str) -> str:
    """An owner's word on what `company` may ask: "changed", "unchanged" when
    it already stood so, or "meanwhile" when it is not `was`, what this owner
    saw: another owner's word came between, and is not undone by a list made without it."""
    _lock(conn, tenant_id)              # a question that is being answered ends first, or finds the new word
    held = allowed(conn, tenant_id, company)
    if held == facts:
        return "unchanged"
    if held != was:
        return "meanwhile"
    conn.execute("INSERT INTO lead_question_allow (tenant_id, company, facts, set_by, set_at) VALUES (%s, %s, %s, %s, %s)", (tenant_id, company, facts, sub, _now()))
    return "changed"


def allowed(conn, tenant_id: str, company: str) -> list:
    row = conn.execute("SELECT facts FROM lead_question_allow WHERE tenant_id = %s AND company = %s ORDER BY number DESC LIMIT 1", (tenant_id, company)).fetchone()
    return list(row[0]) if row else []


_ROW = "id, company, facts, state, given, read_at, origin_kind, origin_ref"


def ask(conn, tenant_id: str, asked: dict, vector=lambda _sub: False) -> tuple:
    """Step 1, the asking company's record: ("again" | "asked", its row), or
    (a refusal's word, None). A key that was used is this question again, whole, or `conflict`.
    `vector(sub)`: whether that account is VECTOR's."""
    _lock(conn, tenant_id)
    now = _now()
    row = conn.execute(f"SELECT {_ROW} FROM lead_question WHERE tenant_id = %s AND ask_key = %s", (tenant_id, asked["key"])).fetchone()
    if row is not None:
        same = (row[1], list(row[2]), row[6], row[7]) == (asked["to"], asked["facts"], asked["origin_kind"], asked["origin_ref"])
        return ("again", row) if same else ("conflict", None)
    if asked["origin_kind"] == "owner":
        # An owner's own message to the lead, in no channel (a channel's answer is read by members), and not
        # VECTOR's, by its account or for a person: what crosses between companies starts with that person's own words.
        row = conn.execute("SELECT sub, receipt->>'through' FROM direction WHERE tenant_id = %s AND id = %s AND role = 'owner' AND target_kind IS NULL",
                           (tenant_id, asked["origin_ref"])).fetchone()
        found = row is not None and not row[1] and not vector(row[0])
    else:
        found = conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND short_id = %s AND kind = 'fleet_task'",
                             (tenant_id, int(asked["origin_ref"].removeprefix("GS-")))).fetchone() is not None
    if not found:
        return "no_origin", None
    if conn.execute("SELECT count(*) FROM lead_question WHERE tenant_id = %s AND side = 'out' AND asked_at > %s",
                    (tenant_id, now - timedelta(days=1))).fetchone()[0] >= ASKED_A_DAY:
        return "too_many", None
    row = conn.execute("INSERT INTO lead_question (tenant_id, id, side, company, facts, state, ask_key, origin_kind, origin_ref, asked_at) "
                       f"VALUES (%s, %s, 'out', %s, %s, 'asked', %s, %s, %s, %s) RETURNING {_ROW}",
                       (tenant_id, "lqn_" + secrets.token_hex(16), asked["to"], asked["facts"], asked["key"], asked["origin_kind"], asked["origin_ref"], now)).fetchone()
    return "asked", row


def give(conn, tenant_id: str, question_id: str, company: str, facts: list) -> tuple:
    """Step 2, in the answering company: (state, values, when its sheet was
    read). Its record is written before the values leave, and never changes."""
    from psycopg.types.json import Jsonb

    _lock(conn, tenant_id)
    now = _now()
    row = conn.execute("SELECT given, read_at FROM lead_question WHERE tenant_id = %s AND id = %s AND side = 'in' AND company = %s AND facts = %s",
                       (tenant_id, question_id, company, facts)).fetchone()
    open_to = allowed(conn, tenant_id, company)
    if not set(facts) <= set(open_to):
        return "not_open", None, None
    if row is not None:
        return "given", row[0], row[1]
    if conn.execute("SELECT count(*) FROM lead_question WHERE tenant_id = %s AND side = 'in' AND company = %s AND asked_at > %s",
                    (tenant_id, company, now - timedelta(days=1))).fetchone()[0] >= A_DAY:
        return "cap", None, None
    sheet = conn.execute("SELECT facts, read_at FROM lead_facts WHERE tenant_id = %s", (tenant_id,)).fetchone()
    if sheet is None or sheet[1] <= now - STALE:
        return "stale", None, sheet[1] if sheet else None
    values = {name: sheet[0][name] for name in facts}
    conn.execute("INSERT INTO lead_question (tenant_id, id, side, company, facts, state, given, read_at, asked_at, ended_at) VALUES (%s, %s, 'in', %s, %s, 'given', %s, %s, %s, %s)",
                 (tenant_id, question_id, company, facts, Jsonb(values), sheet[1], now, now))
    return "given", values, sheet[1]


def end(conn, tenant_id: str, question_id: str, state: str, values, read_at) -> tuple:
    """Step 3, the asking company's record again: `asked` becomes the outcome, once. Its row as it then stands."""
    from psycopg.types.json import Jsonb

    conn.execute("UPDATE lead_question SET state = %s, given = %s, read_at = %s, ended_at = %s WHERE tenant_id = %s AND id = %s AND side = 'out' AND state = 'asked'",
                 (state, None if values is None else Jsonb(values), read_at, _now(), tenant_id, question_id))
    return conn.execute(f"SELECT {_ROW} FROM lead_question WHERE tenant_id = %s AND id = %s AND side = 'out'", (tenant_id, question_id)).fetchone()


def answer(row: tuple) -> tuple:
    """(status, body) from the asking company's own record."""
    question_id, company, _facts_asked, state, given, read_at = row[:6]
    out = {"schema": 1, "id": question_id, "from": company, "state": state, "read_at": _iso(read_at), "facts": given if state == "given" else None}
    if state == "given":
        return 200, out
    code, words = {"not_open": ("not_open", "that company does not share this"), "stale": ("stale", "that company's facts are too old"),
                   "cap": ("cap", f"{A_DAY} questions a day to one company"), "asked": ("busy", "ask again with the same key")}[state]
    return {"cap": 429, "asked": 503}.get(state, 409), {**out, "error": {"code": code, "message": words}}


def check_page(value) -> int | None:
    """`page` of the owners' list: 1 when it is left out."""
    return 1 if value is None else int(value) if re.fullmatch(r"[1-9][0-9]{0,5}", value) else None


def listed(conn, tenant_id: str, companies: list, name, page: int = 1) -> dict:
    """The owners' page: what each other company may ask, every change to that, this company's own sheet, and each question of either side.
    Newest first, SHOWN of each a page; `next` is the page after it, for as long as there is one."""
    changes = conn.execute("SELECT company, facts, set_by, set_at FROM lead_question_allow WHERE tenant_id = %s ORDER BY number DESC LIMIT %s OFFSET %s", (tenant_id, SHOWN + 1, (page - 1) * SHOWN)).fetchall()
    rows = conn.execute("SELECT id, side, company, facts, state, given, read_at, origin_kind, origin_ref, asked_at FROM lead_question WHERE tenant_id = %s "
                        "ORDER BY asked_at DESC, id LIMIT %s OFFSET %s", (tenant_id, SHOWN + 1, (page - 1) * SHOWN)).fetchall()
    sheet = conn.execute("SELECT facts, read_at FROM lead_facts WHERE tenant_id = %s", (tenant_id,)).fetchone()
    return {"offers": list(FACTS), "companies": [{"company": company, "facts": allowed(conn, tenant_id, company)} for company in companies],
            "changes": [{"company": c, "facts": list(f), "by": name(sub), "account": sub, "at": _iso(at)} for c, f, sub, at in changes[:SHOWN]],
            "sheet": {"facts": sheet[0], "read_at": _iso(sheet[1])} if sheet else None,
            "questions": [{"id": i, "side": side, "company": c, "facts": list(f), "state": state, "given": given, "read_at": _iso(read_at),
                           "origin": {"kind": kind, "ref": ref} if kind else None, "at": _iso(at)}
                          for i, side, c, f, state, given, read_at, kind, ref, at in rows[:SHOWN]],
            "next": page + 1 if max(len(changes), len(rows)) > SHOWN else None}
