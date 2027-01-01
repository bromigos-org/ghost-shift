"""Who may see a company's numbers when its people change (docs/pages.md,
"When someone joins").

The broker reads every page source as the company, so a source marked for
`members` reaches whoever the store's configuration makes a member. When
that changes (a new member, or a viewer made a member), an owner is asked
once, for that person, which way the company's members-audience sources go:

    members   keep them for members: the person sees them like any member
    owners    make them owners-only: from then on only owners see them

Until an owner answers, the person is held: on their pages each of those
sources shows `not_allowed` ("held until an owner decides"). Nobody else's
access changes while it is pending, and a question nobody answered keeps
the hold when it expires: it fails closed. A person who gains nothing by
the change (an owner made a member, a member made a viewer, a new viewer:
viewers open no members' page) is not asked about. The first seeding of a
company, when it had nobody yet, asks nothing: its people are the ones its
owner set up.

The question is an ordinary request (source adapter `audience`) in the
owners' pages session, asked inside the seeding's own transaction, so a
member is never written without it. Its requester names the person and the
sources listed; its answer is the decision. What it leaves in force is kept
in two tables of its own (migration 101), so a store restart and
the broker's next registry find it as it was: `access_hold`, one row per
membership and source the question listed, until an owner answers (one
with no source for a question from before it that named none readable);
and `access_override`, one row per source an owner made owners-only.
Part of the session store's image, beside sessions.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta

__all__ = ["CHOICES", "ASK_DAYS", "HOLD_SQL", "hold", "reviewed", "members_sources", "with_overrides", "overrides", "ask", "held", "holds", "is_review", "decide"]

CHOICES = ("members", "owners")
# How long the owners' question stays open. An unanswered one keeps the hold:
# it fails closed, and never widens by itself.
ASK_DAYS = 30
HELD_WHY = "held until an owner decides whether someone new may see this company's numbers"


def reviewed(before: str | None, role: str) -> bool:
    """Does a change of a person's role (None before: new) need an owner's
    decision? Only one that gives them what members see and they could not
    see before."""
    return role == "member" and before not in ("owner", "member")


def members_sources(registry: list | None) -> list:
    """The broker's sources a member may see (the store's own `store.*`
    sources are the store's records, shown to members by every other screen
    too, and are not asked about)."""
    return sorted({e["name"] for e in registry or [] if isinstance(e, dict) and isinstance(e.get("name"), str)
                   and e.get("audience") == "members"})


def with_overrides(registry: list | None, owners_only: set) -> list | None:
    """The broker's registry with an owner's "owners only" laid over it."""
    if registry is None:
        return None
    return [dict(e, audience="owners") if isinstance(e, dict) and e.get("name") in owners_only else e for e in registry]


def overrides(conn, tenant_id: str) -> set:
    """Every source an owner made owners-only by answering a review (`access_override`)."""
    return {name for (name,) in conn.execute("SELECT source FROM access_override WHERE tenant_id = %s", (tenant_id,)).fetchall()}


def holds(conn, tenant_id: str, sub: str | None) -> list:
    """The sources this person is held from by name (`access_hold`), sorted.
    A row with no source (a question from before migration 101 that named
    none readable) names nothing here, and still holds them (`held`)."""
    if not sub:
        return []
    return [name for (name,) in conn.execute("SELECT source FROM access_hold WHERE tenant_id = %s AND sub = %s AND source IS NOT NULL ORDER BY source",
                                             (tenant_id, sub)).fetchall()]


def held(conn, tenant_id: str, sub: str | None) -> bool:
    """Is this person waiting on an owner's decision (asked and not answered,
    or expired unanswered)? Held, they see none of the members' sources: a
    source the broker lists later was never asked about, and stays held too."""
    return bool(sub) and conn.execute("SELECT 1 FROM access_hold WHERE tenant_id = %s AND sub = %s LIMIT 1", (tenant_id, sub)).fetchone() is not None


# Insert only: the request role may not update a hold (migration 101 grants
# SELECT, INSERT, DELETE). A row already there for the membership and source
# stays with the question that wrote it; `decide` re-holds from any other.
HOLD_SQL = ("INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, sub, source) DO NOTHING")


def hold(conn, tenant_id: str, sub: str, listed, request_id: str, since: datetime) -> None:
    """One question's hold on a person: a row per source name it listed, or,
    when it lists none readable, one row with no source (held all the same)."""
    names = [n for n in (listed if isinstance(listed, list) else []) if isinstance(n, str) and 1 <= len(n) <= 200]
    for source in names or [None]:
        conn.execute(HOLD_SQL, (tenant_id, sub, source, request_id, since))


def is_review(conn, tenant_id: str, request_id: str) -> bool:
    return conn.execute("SELECT 1 FROM request WHERE tenant_id = %s AND id = %s AND source_adapter = 'audience'",
                        (tenant_id, request_id)).fetchone() is not None


def ask(store, conn, tenant, before: dict, members, now: datetime) -> list:
    """Inside the seeding's transaction, before the members are written: one
    owners' question for each person whose new role needs one. `before` is
    the company's members as they were ({sub: role}); empty is a first
    seeding, which asks about no one. With no members' source to ask about,
    nothing is asked and no one is held. Returns [(sub, "Q-n")]."""
    from psycopg.types.json import Jsonb

    import pages
    from agentlib import sessionids as ids

    if not before:
        return []
    changed = [(sub, role) for sub, role in members if reviewed(before.get(sub), role)]
    if not changed:
        return []
    registry_row = conn.execute("SELECT registry FROM page_source WHERE tenant_id = %s", (tenant.id,)).fetchone()
    sources = members_sources(registry_row[0] if registry_row else [])
    if not sources:
        return []
    opened = []
    for sub, role in changed:
        session_id = store.ensure_session(conn, tenant, pages.OWNERS_ANCHOR, pages.KIND, "Pages for owners", "pages", now)
        asked = conn.execute("SELECT count(*) FROM request WHERE tenant_id = %s AND source_adapter = 'audience' AND requester->>'for' = %s",
                             (tenant.id, sub)).fetchone()[0]
        request_id = ids.request_id(tenant.id, session_id, f"audience|{sub}|{asked + 1}")
        number = conn.execute("SELECT next_request FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,)).fetchone()[0]
        name = store.person_name(tenant, sub)
        how = "was made a member" if before.get(sub) else "joined as a member"
        listed = ", ".join(sources)
        stored = {"category": "direction",
                  "question": f"{name} {how}: may members still see these page sources?"[:200],
                  "scope": f"{len(sources)} members' page source{'s' if len(sources) != 1 else ''}: {listed}"[:200],
                  "why": ("The broker reads them as the company, so every member sees them. Until an owner answers, "
                          f"{name} does not, and nobody else's access changes.")[:300],
                  "options": [{"id": "members", "label": "Keep them for members", "effect": f"{name} sees them like every member.", "kind": "choose"},
                              {"id": "owners", "label": "Owners only",
                               "effect": "Only owners see them from now on; members' pages show them as not allowed.", "kind": "choose"}],
                  "recommendation": None, "eligible": {"roles": ["owner"], "subs": []},
                  "expires_at": (now + timedelta(days=ASK_DAYS)).isoformat().replace("+00:00", "Z"), "continue": False,
                  "checked": f"Listed: {listed}"[:300], "pick_why": None}
        requester = {"kind": "system", "id": "store", "for": sub, "from": before.get(sub), "role": role, "sources": sources}
        seq = store._next_seq(conn, tenant, session_id)
        conn.execute(
            "INSERT INTO request (tenant_id, id, short_id, session_id, requester, source_adapter, version, category, question, detail, scope, "
            "options, recommendation, why, eligible, expires_at, continue_work, opened_seq, created_at, updated_at, checked) "
            "VALUES (%s, %s, %s, %s, %s, 'audience', 1, %s, %s, NULL, %s, %s, NULL, %s, %s, %s, false, %s, %s, %s, %s)",
            (tenant.id, request_id, number, session_id, Jsonb(requester), stored["category"], stored["question"], stored["scope"],
             Jsonb(stored["options"]), stored["why"], Jsonb(stored["eligible"]), now + timedelta(days=ASK_DAYS), seq, now, now, stored["checked"]))
        # The hold itself, one row per source listed: kept until an owner answers (migration 101).
        hold(conn, tenant.id, sub, sources, request_id, now)
        store._store_event(conn, tenant, session_id, seq, "request.opened", f"audience/{request_id}",
                           {**stored, "request_id": request_id, "short_id": f"Q-{number}", "version": 1}, now)
        conn.execute("UPDATE tenant SET next_request = %s WHERE id = %s", (number + 1, tenant.id))
        opened.append((sub, f"Q-{number}"))
    return opened


def decide(conn, tenant_id: str, request_id: str, choice: str, by: str, now: datetime) -> None:
    """An owner's answer to a review, inside the answer's own transaction,
    after the request is marked answered: the question's holds are lifted,
    and any other question about the same person still waiting holds them
    again with its own rows;
    `owners` keeps owners-only for each listed source (`access_override`)
    and lays it over the registry the store holds now; the broker's next
    registry gets the same (`overrides`)."""
    from psycopg.types.json import Jsonb

    conn.execute("DELETE FROM access_hold WHERE tenant_id = %s AND request_id = %s", (tenant_id, request_id))
    row = conn.execute("SELECT requester->'sources', requester->>'for' FROM request WHERE tenant_id = %s AND id = %s", (tenant_id, request_id)).fetchone()
    # Another question about the same person still waiting (asked again, or
    # expired unanswered) keeps its own claim: its holds are written again.
    for other, listed, since in conn.execute(
            "SELECT r.id, r.requester->'sources', r.created_at FROM request r JOIN member m ON m.tenant_id = r.tenant_id AND m.sub = r.requester->>'for' "
            "WHERE r.tenant_id = %s AND r.source_adapter = 'audience' AND r.requester->>'for' = %s AND r.state IN ('open', 'expired') AND r.id <> %s "
            "ORDER BY r.created_at, r.id", (tenant_id, row[1] if row else None, request_id)).fetchall():
        hold(conn, tenant_id, row[1], listed, other, since)
    if choice != "owners":
        return
    for source in (row[0] if row and isinstance(row[0], list) else []):
        if isinstance(source, str) and 1 <= len(source) <= 200:
            conn.execute("INSERT INTO access_override (tenant_id, source, audience, request_id, decided_by, decided_at) "
                         "VALUES (%s, %s, 'owners', %s, %s, %s) ON CONFLICT (tenant_id, source) DO NOTHING",
                         (tenant_id, source, request_id, by[:128], now))
    registry_row = conn.execute("SELECT registry FROM page_source WHERE tenant_id = %s FOR UPDATE", (tenant_id,)).fetchone()
    if registry_row is not None:
        conn.execute("UPDATE page_source SET registry = %s WHERE tenant_id = %s",
                     (Jsonb(with_overrides(registry_row[0], overrides(conn, tenant_id))), tenant_id))
