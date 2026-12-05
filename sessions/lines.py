"""Lines of work have members (the related change; docs/sessions.md, "Lines of work").

A line of work is a module of the company's tracker (its key, as the
tracker names it). Here it gains people: its lead, set by an owner; its
members, added and removed by the lead, an owner, or the lead agent as the
line's steward; and its audience: an owners-only line is changed by an
owner alone. The steward acts by default, on the same footing as a person,
marked as the steward's and with why, and never adds anyone to an
owners-only line, never sets a lead and never removes one.

Every change is a row of the line's history (`line_change`) with who made
it and why, and a `line.member` event on the company's stream (who and what,
never words beyond the steward's why). An Undo is the inverse change, made
now and linked to the one it undoes; a change that later changes overtook
cannot be undone.

Standard library only (psycopg is the caller's); part of the store's image.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime

LINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}")
ANCHOR = "lines:lab"
KIND = "tracker"           # a standing session kind the store already has (never listed as work)
ACTIONS = ("joined", "left", "lead", "audience", "flagged", "unflagged")
MAX_MEMBERS = 200
# The steward removes a member it flagged for no work on the line only after
# they and the line's lead were told and this many days passed.
FLAG_NOTICE_DAYS = 7
RULE_RE = re.compile(r"[a-z][a-z0-9_-]{0,59}")
_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _id() -> str:
    return "lnc_" + "".join(secrets.choice(_ALPHABET) for _ in range(26))


def _iso(moment) -> str | None:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _as_tenant(conn, tenant_id: str) -> None:
    """sessions.as_tenant: the request role and the one tenant whose rows it may see."""
    conn.execute("SET LOCAL ROLE sessions_app")
    conn.execute("SELECT set_config('app.tenant', %s, true)", (tenant_id,))


def policy(conn, tenant_id: str, line: str) -> dict | None:
    row = conn.execute("SELECT audience FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant_id, line)).fetchone()
    return {"audience": row[0]} if row else None


def members(conn, tenant_id: str, line: str) -> dict:
    """sub -> role (lead or member). A ghost's sub is `ghost:<id>`."""
    return dict(conn.execute("SELECT sub, role FROM line_member WHERE tenant_id = %s AND line = %s", (tenant_id, line)).fetchall())


def modules(conn, tenant_id: str) -> dict:
    """The company's live tracker modules: id -> name."""
    return {str(m): (n or None) for m, n in conn.execute(
        "SELECT record->>'module', record->>'name' FROM tracker_entry WHERE tenant_id = %s AND what = 'module' AND removed_at IS NULL "
        "AND record->>'module' IS NOT NULL", (tenant_id,)).fetchall()}


def _resolve(known: dict, line: str) -> tuple:
    """(key, None) for the one module a line means, written as its id or its
    name in any case; (line, None) when the tracker has no such module yet;
    (None, ids) when several modules share that name."""
    if line in known:
        return line, None
    folded = (line or "").casefold()
    found = sorted(m for m, n in known.items() if m.casefold() == folded or (n and n.casefold() == folded))
    if len(found) == 1:
        return found[0], None
    return (None, found) if found else (line, None)


def key_of(conn, tenant_id: str, line: str) -> str:
    """One module is one line: its key is the module's id in the tracker,
    however it is written (its id, or its name in any case). A line the
    tracker has no module for keeps the words it was written with."""
    key, several = _resolve(modules(conn, tenant_id), line)
    if key is None:
        raise Refused(409, "conflict", "several modules have that name: name the line by its module's id")
    return key


def fold(conn, tenant_id: str) -> list:
    """Fold every line written under a module's name (or another spelling of
    its id) into the line keyed by that module's id: its policy, people and
    history, so one module is exactly one line whatever was first written.

    Runs with the store's own rights (before the request role is taken),
    for this one company only, in the caller's transaction; changes no
    schema. Two leads become one: the one set last stays lead. A person on
    both stays on once: the earliest since, a lead if either, flagged only
    if flagged on both (the earliest flag). The stricter audience wins.
    Returns [(written, key)] for what it folded."""
    from psycopg.types.json import Jsonb

    known = modules(conn, tenant_id)
    if not known:
        return []
    written = [r[0] for r in conn.execute("SELECT line FROM line_policy WHERE tenant_id = %s", (tenant_id,)).fetchall()]
    todo = [(w, _resolve(known, w)[0]) for w in written]
    todo = [(w, k) for w, k in todo if k is not None and k != w]
    if not todo:
        return []
    # Two folds at once (a read and the steward's pass) take turns.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('lines.fold'), hashtext(%s))", (tenant_id,))
    done = []
    for old, key in todo:
        row = conn.execute("SELECT audience, set_by, set_at FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant_id, old)).fetchone()
        if row is None:
            continue    # the other fold did it
        conn.execute("INSERT INTO line_policy (tenant_id, line, audience, set_by, set_at) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, line) "
                     "DO UPDATE SET audience = CASE WHEN line_policy.audience = 'owners' OR EXCLUDED.audience = 'owners' THEN 'owners' ELSE 'members' END",
                     (tenant_id, key, row[0], Jsonb(row[1]), row[2]))
        leads = {line: sub for line, sub in conn.execute(
            "SELECT line, sub FROM line_member WHERE tenant_id = %s AND line IN (%s, %s) AND role = 'lead'", (tenant_id, old, key)).fetchall()}
        if len(set(leads.values())) == 2:
            last = conn.execute("SELECT sub FROM line_change WHERE tenant_id = %s AND line IN (%s, %s) AND action = 'lead' ORDER BY seq DESC LIMIT 1",
                                (tenant_id, old, key)).fetchone()
            keep = last[0] if last and last[0] in leads.values() else leads[key]
            conn.execute("UPDATE line_member SET role = 'member' WHERE tenant_id = %s AND line IN (%s, %s) AND role = 'lead' AND sub <> %s",
                         (tenant_id, old, key, keep))
        theirs = {r[0]: r[1:] for r in conn.execute("SELECT sub, role, since, flagged_at, flag_rule FROM line_member WHERE tenant_id = %s AND line = %s",
                                                    (tenant_id, key)).fetchall()}
        for sub, role, since, flagged_at, flag_rule in conn.execute(
                "SELECT sub, role, since, flagged_at, flag_rule FROM line_member WHERE tenant_id = %s AND line = %s", (tenant_id, old)).fetchall():
            if sub not in theirs:
                conn.execute("UPDATE line_member SET line = %s WHERE tenant_id = %s AND line = %s AND sub = %s", (key, tenant_id, old, sub))
                continue
            o_role, o_since, o_flagged, o_rule = theirs[sub]
            both_flagged = flagged_at is not None and o_flagged is not None
            first = min((f for f in (flagged_at, o_flagged) if f is not None), default=None) if both_flagged else None
            conn.execute("UPDATE line_member SET role = %s, since = %s, flagged_at = %s, flag_rule = %s WHERE tenant_id = %s AND line = %s AND sub = %s",
                         ("lead" if "lead" in (role, o_role) else "member", min(since, o_since), first,
                          (flag_rule if first == flagged_at else o_rule) if first else None, tenant_id, key, sub))
            conn.execute("DELETE FROM line_member WHERE tenant_id = %s AND line = %s AND sub = %s", (tenant_id, old, sub))
        conn.execute("UPDATE line_change SET line = %s WHERE tenant_id = %s AND line = %s", (key, tenant_id, old))
        conn.execute("DELETE FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant_id, old))
        done.append((old, key))
    return done


def known_people(store, tenant) -> set:
    """Who may be on a line: the company's people, and its ghosts (`ghost:<id>`)."""
    return {s for s, _r in tenant.members} | {f"ghost:{g}" for g in getattr(store.config, "ghost_ids", ()) or ()}


def may_change(who: dict, line_policy: dict | None, current: dict, action: str) -> None:
    """Raise Refused unless `who` may make this change to the line."""
    owners_only = (line_policy or {}).get("audience") == "owners"
    kind, role, sub = who["kind"], who.get("role"), who.get("id")
    if kind == "person" and role == "owner":
        return
    if action in ("lead", "audience"):
        raise Refused(403, "forbidden", "an owner sets a line's lead and who it is for")
    if owners_only:
        raise Refused(403, "forbidden", "a line for owners is changed by an owner")
    if kind == "steward":
        return
    if kind == "person" and role == "member" and current.get(sub) == "lead":
        return
    raise Refused(403, "forbidden", "the line's lead or an owner adds and removes its people")


def change(store, conn, tenant, who: dict, line: str, action: str, now: datetime, sub: str | None = None, audience: str | None = None,
           why: str | None = None, undoes: str | None = None, rule: str | None = None) -> dict:
    """One change to a line, inside the caller's transaction: checked,
    applied, kept in the line's history and said on the stream."""
    from psycopg.types.json import Jsonb

    if not LINE_RE.fullmatch(line or ""):
        raise Refused(400, "bad_request", "a line of work is named as the tracker names it")
    if action not in ACTIONS:
        raise Refused(400, "bad_request", "joined, left, lead, audience, flagged or unflagged")
    if rule is not None and not RULE_RE.fullmatch(rule):
        raise Refused(400, "bad_request", "a rule is a short name")
    line = key_of(conn, tenant.id, line)
    line_policy = policy(conn, tenant.id, line)
    current = members(conn, tenant.id, line)
    may_change(who, line_policy, current, action)
    known = known_people(store, tenant)
    if action in ("joined", "left", "lead", "flagged", "unflagged") and sub not in known:
        raise Refused(400, "bad_request", "not one of the company's people or ghosts")
    if action == "lead" and sub.startswith("ghost:"):
        raise Refused(400, "bad_request", "a line's lead is a person")
    if who["kind"] == "steward":
        if action in ("left", "flagged") and current.get(sub) == "lead":
            raise Refused(403, "forbidden", "the steward never removes a line's lead")
        if not why or not rule:
            raise Refused(400, "bad_request", "the steward says why, and which rule")
        if action == "left" and rule == "no-work":
            flagged = conn.execute("SELECT flagged_at FROM line_member WHERE tenant_id = %s AND line = %s AND sub = %s", (tenant.id, line, sub)).fetchone()
            if not flagged or flagged[0] is None or (now - flagged[0]).days < FLAG_NOTICE_DAYS:
                raise Refused(409, "conflict", f"flag them first, and remove them {FLAG_NOTICE_DAYS} days after they and the lead were told")
    if line_policy is None:
        conn.execute("INSERT INTO line_policy (tenant_id, line, audience, set_by, set_at) VALUES (%s, %s, 'members', %s, %s)",
                     (tenant.id, line, Jsonb(_by(who)), now))
    role = None
    if action == "joined":
        if sub in current:
            raise Refused(409, "conflict", "already on this line")
        if len(current) >= MAX_MEMBERS:
            raise Refused(409, "conflict", f"a line has at most {MAX_MEMBERS} people")
        role = "member"
        conn.execute("INSERT INTO line_member (tenant_id, line, sub, role, since) VALUES (%s, %s, %s, 'member', %s)", (tenant.id, line, sub, now))
    elif action == "left":
        if sub not in current:
            raise Refused(409, "conflict", "not on this line")
        role = current[sub]
        conn.execute("DELETE FROM line_member WHERE tenant_id = %s AND line = %s AND sub = %s", (tenant.id, line, sub))
    elif action in ("flagged", "unflagged"):
        if sub not in current:
            raise Refused(409, "conflict", "not on this line")
        role = current[sub]
        conn.execute("UPDATE line_member SET flagged_at = %s, flag_rule = %s WHERE tenant_id = %s AND line = %s AND sub = %s",
                     (now if action == "flagged" else None, rule if action == "flagged" else None, tenant.id, line, sub))
    elif action == "lead":
        # The lead is one person: the one who led steps back to member.
        conn.execute("UPDATE line_member SET role = 'member' WHERE tenant_id = %s AND line = %s AND role = 'lead'", (tenant.id, line))
        conn.execute("INSERT INTO line_member (tenant_id, line, sub, role, since) VALUES (%s, %s, %s, 'lead', %s) ON CONFLICT (tenant_id, line, sub) "
                     "DO UPDATE SET role = 'lead'", (tenant.id, line, sub, now))
        role = "lead"
    else:
        if audience not in ("members", "owners"):
            raise Refused(400, "bad_request", "audience: members or owners")
        conn.execute("UPDATE line_policy SET audience = %s, set_by = %s, set_at = %s WHERE tenant_id = %s AND line = %s",
                     (audience, Jsonb(_by(who)), now, tenant.id, line))
    change_id = _id()
    conn.execute("INSERT INTO line_change (tenant_id, id, line, sub, action, role, audience, by_who, why, rule, undoes, at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant.id, change_id, line, sub, action, role, audience, Jsonb(_by(who)), why, rule, undoes, now))
    if undoes:
        conn.execute("UPDATE line_change SET undone_by = %s WHERE tenant_id = %s AND id = %s", (change_id, tenant.id, undoes))
    session_id = store.ensure_session(conn, tenant, ANCHOR, KIND, "Lines of work", "tracker", now)
    store._store_event(conn, tenant, session_id, store._next_seq(conn, tenant, session_id), "line.member", f"line/{change_id}",
                       {"line": line, "action": action, "person": store_person(store, tenant, sub) if sub else None, "role": role, "audience": audience,
                        "by_kind": who["kind"], "change_id": change_id, "undoes": undoes, "rule": rule}, now, actor=_by(who))
    lead = next((s for s, r in members(conn, tenant.id, line).items() if r == "lead"), None)
    return {"change_id": change_id, "line": line, "name": modules(conn, tenant.id).get(line), "action": action, "role": role, "sub": sub, "lead": lead}


def _by(who: dict) -> dict:
    return {"kind": who["kind"], "id": str(who.get("id") or who["kind"])[:80]}


def store_person(store, tenant, sub: str) -> str:
    return sub if sub.startswith("ghost:") else store.person_ref_of(tenant, sub)


def name_of(store, tenant, sub: str) -> str:
    return sub.split(":", 1)[1] if sub.startswith("ghost:") else store.person_name(tenant, sub)


def undo(store, conn, tenant, who: dict, change_id: str, now: datetime) -> dict:
    """The inverse of one change, made now and linked to it. Only the
    latest change about that person (or the line's audience) can be undone."""
    row = conn.execute("SELECT line, sub, action, role, audience, undone_by, seq FROM line_change WHERE tenant_id = %s AND id = %s",
                       (tenant.id, change_id)).fetchone()
    if row is None:
        raise Refused(404, "not_found", "no such change")
    line, sub, action, role, audience, undone_by, seq = row
    if undone_by:
        raise Refused(409, "conflict", "already undone")
    later = conn.execute("SELECT 1 FROM line_change WHERE tenant_id = %s AND line = %s AND seq > %s AND id <> %s AND "
                         "((%s::text IS NOT NULL AND sub = %s) OR (%s = 'audience' AND action = 'audience')) LIMIT 1",
                         (tenant.id, line, seq, change_id, sub, sub, action)).fetchone()
    if later:
        raise Refused(409, "conflict", "a later change overtook it: change it again instead")
    why = f"Undo of {change_id}"
    if action in ("flagged", "unflagged"):
        return change(store, conn, tenant, who, line, "unflagged" if action == "flagged" else "flagged", now, sub=sub, why=why, undoes=change_id,
                      rule="undo" if who["kind"] == "steward" else None)
    if action == "joined":
        return change(store, conn, tenant, who, line, "left", now, sub=sub, why=why, undoes=change_id)
    if action == "left":
        out = change(store, conn, tenant, who, line, "joined", now, sub=sub, why=why, undoes=change_id)
        if role == "lead" and who["kind"] == "person" and who.get("role") == "owner":
            change(store, conn, tenant, who, line, "lead", now, sub=sub, why=why)
        return out
    if action == "lead":
        raise Refused(409, "conflict", "set another lead instead")
    previous = conn.execute("SELECT audience FROM line_change WHERE tenant_id = %s AND line = %s AND action = 'audience' AND seq < %s ORDER BY seq DESC LIMIT 1",
                            (tenant.id, line, seq)).fetchone()
    return change(store, conn, tenant, who, line, "audience", now, audience=previous[0] if previous else "members", why=why, undoes=change_id)


def lines(store, tenant, role: str, viewer: str | None) -> list:
    """The company's lines with people, an owners' line only for an owner."""
    with store.pool.connection() as conn, conn.transaction():
        fold(conn, tenant.id)
        _as_tenant(conn, tenant.id)
        names = modules(conn, tenant.id)
        rows = conn.execute("SELECT line, audience FROM line_policy WHERE tenant_id = %s ORDER BY line", (tenant.id,)).fetchall()
        out = []
        for line, audience in rows:
            if audience == "owners" and role != "owner":
                continue
            people = members(conn, tenant.id, line)
            out.append({"line": line, "name": names.get(line), "audience": audience, "people": _people(store, tenant, people, viewer),
                        "mine": people.get(viewer) if viewer else None})
    out.sort(key=lambda l: ((l["name"] or l["line"]).casefold(), l["line"]))
    return out


def _people(store, tenant, people: dict, viewer: str | None) -> list:
    ordered = sorted(people.items(), key=lambda kv: (kv[1] != "lead", kv[0].startswith("ghost:"), name_of(store, tenant, kv[0]).lower()))
    return [{"person_id": store_person(store, tenant, sub), "name": name_of(store, tenant, sub), "kind": "ghost" if sub.startswith("ghost:") else "person",
             "role": r, "me": sub == viewer} for sub, r in ordered]


def one(store, tenant, role: str, viewer: str | None, line: str) -> dict | None:
    """A line with its people and its history, the latest first."""
    with store.pool.connection() as conn, conn.transaction():
        fold(conn, tenant.id)
        _as_tenant(conn, tenant.id)
        names = modules(conn, tenant.id)
        line, several = _resolve(names, line)
        if line is None:
            return None
        found = policy(conn, tenant.id, line)
        if found is None or (found["audience"] == "owners" and role != "owner"):
            return None
        people = members(conn, tenant.id, line)
        flagged = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT sub, flagged_at, flag_rule FROM line_member WHERE tenant_id = %s AND line = %s "
                                                             "AND flagged_at IS NOT NULL", (tenant.id, line)).fetchall()}
        history = conn.execute("SELECT id, sub, action, role, audience, by_who, why, undoes, undone_by, at, rule FROM line_change WHERE tenant_id = %s "
                               "AND line = %s ORDER BY seq DESC LIMIT 200", (tenant.id, line)).fetchall()
        repeats = _repeats(conn.execute("SELECT id, sub, action FROM line_change WHERE tenant_id = %s AND line = %s AND action IN ('joined', 'left', 'lead') "
                                        "ORDER BY seq", (tenant.id, line)).fetchall())
    return {"line": line, "name": names.get(line), "audience": found["audience"], "people": _people(store, tenant, people, viewer),
            "flagged": [{"person_id": store_person(store, tenant, sub), "name": name_of(store, tenant, sub), "since": _iso(at), "rule": rule}
                        for sub, (at, rule) in flagged.items()],
            "history": [{"change_id": h[0], "person": {"person_id": store_person(store, tenant, h[1]), "name": name_of(store, tenant, h[1])} if h[1] else None,
                         "action": h[2], "role": h[3], "audience": h[4], "by": {"kind": h[5].get("kind"),
                                                                                 **({"name": store.person_name(tenant, h[5].get("id"))}
                                                                                    if h[5].get("kind") == "person" else {})},
                         "why": h[6], "rule": h[10], "undoes": h[7], "undone_by": h[8], "at": _iso(h[9]), "repeat": h[0] in repeats} for h in history]}


def _repeats(changes) -> set:
    """The changes that changed nothing when read in order: a join of someone
    already on the line, a leave of someone already off it. Only a fold
    makes one (a person added under the module's name and under its id), as
    a change refuses both; a surface may show them muted or not at all."""
    on, out = set(), set()
    for change_id, sub, action in changes:
        if action == "lead":
            on.add(sub)
        elif action == "joined":
            if sub in on:
                out.add(change_id)
            on.add(sub)
        elif sub in on:
            on.discard(sub)
        else:
            out.add(change_id)
    return out


def people_of(conn, tenant_id: str, line: str) -> set | None:
    """A line's people (subs), or None when the line has no members yet
    (sharing then falls back to the people with open work in it)."""
    found = {r[0] for r in conn.execute("SELECT sub FROM line_member WHERE tenant_id = %s AND line = %s", (tenant_id, line)).fetchall()}
    return found or None


OPEN_GROUPS = ("backlog", "unstarted", "started", "triage")


def assignees_of(record: dict, by_name: dict, ghosts: set) -> list:
    """Each assignee of a tracker item with the company's people (or ghost)
    it can mean: one when a rule decides, none or several when it cannot."""
    out = []
    for who in record.get("assignees") or []:
        if not isinstance(who, dict):
            continue
        if who.get("kind") == "ghost" and who.get("ghost") in ghosts:
            out.append((who, {f"ghost:{who['ghost']}"}))
        elif who.get("kind") == "person":
            out.append((who, set(by_name.get(str(who.get("name") or "").lower(), set()))))
    return out


def steward_view(store, tenant, now: datetime) -> dict:
    """What the steward decides from (docs/sessions.md, "Lines of work"):
    every line with its people (since when, flagged when and by which rule)
    and who has work on it in the tracker (open items, when last touched),
    and the assignees no rule can match to one person (no one, or several)."""
    ghosts = set(getattr(store.config, "ghost_ids", ()) or ())
    by_name: dict = {}
    for sub, own in (getattr(tenant, "tracker_names", ()) or ()):
        for name in own:
            by_name.setdefault(name.lower(), set()).add(sub)
    with store.pool.connection() as conn, conn.transaction():
        fold(conn, tenant.id)
        _as_tenant(conn, tenant.id)
        names = modules(conn, tenant.id)
        policies = dict(conn.execute("SELECT line, audience FROM line_policy WHERE tenant_id = %s", (tenant.id,)).fetchall())
        people: dict = {}
        for line, sub, role, since, flagged_at, flag_rule in conn.execute(
                "SELECT line, sub, role, since, flagged_at, flag_rule FROM line_member WHERE tenant_id = %s", (tenant.id,)).fetchall():
            people.setdefault(line, []).append({"who": store_person(store, tenant, sub), "name": name_of(store, tenant, sub), "role": role,
                                                "since": _iso(since), "flagged_at": _iso(flagged_at), "flag_rule": flag_rule})
        work: dict = {}
        unmatched = []
        for record, updated_at in conn.execute("SELECT record, updated_at FROM tracker_entry WHERE tenant_id = %s AND what = 'item' AND removed_at IS NULL",
                                               (tenant.id,)).fetchall():
            for line in record.get("modules") or []:
                if not LINE_RE.fullmatch(str(line)):
                    continue
                for who, subs in assignees_of(record, by_name, ghosts):
                    if len(subs) != 1:
                        unmatched.append({"line": line, "line_name": names.get(line), "name": str(who.get("name") or who.get("ghost") or "")[:80], "ref": record.get("ref"),
                                          "title": str(record.get("title") or "")[:120],
                                          "candidates": [{"who": store_person(store, tenant, s), "name": name_of(store, tenant, s)} for s in sorted(subs)]})
                        continue
                    (sub,) = subs
                    entry = work.setdefault(line, {}).setdefault(sub, {"who": store_person(store, tenant, sub), "name": name_of(store, tenant, sub),
                                                                        "open": 0, "last": None, "refs": []})
                    if record.get("group") in OPEN_GROUPS:
                        entry["open"] += 1
                        if len(entry["refs"]) < 3 and record.get("ref"):
                            entry["refs"].append(record["ref"])
                    if entry["last"] is None or updated_at > entry["last"]:
                        entry["last"] = updated_at
    lines_ = sorted(set(policies) | set(people) | set(work))
    return {"now": _iso(now), "lines": [{"line": line, "name": names.get(line), "audience": policies.get(line, "members"), "people": people.get(line, []),
                                         "work": [{**w, "last": _iso(w["last"])} for w in (work.get(line) or {}).values()]} for line in lines_],
            "unmatched": unmatched[:50]}
