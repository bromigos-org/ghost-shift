"""A person's own new computer (docs/sessions.md, "Your own computers").

Two things `ghost setup bromigos` needs once its person has signed in and the
computer has joined the lab's network:

- the model gateway: its address and the key the lab keeps for that person's
  own ghosts, given only to the accounts the configuration names
  (`own_gateway.subs`), so nobody pastes a key;
- the machine's public hand-off key, registered for a company by one of its
  owners, which the company's lead then takes beside the keys pinned in its
  settings (lead/handoff.py).

Both are the person's alone: never a personal access token's (a script), a
delegation's (the person's VECTOR) or VECTOR's seat's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

KEY_RE = re.compile(r"ed25519:[A-Za-z0-9+/]{43}=")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}")
# The most live keys a company has, as the lead's own list (lead/handoff.py MAX_KEYS).
MAX_KEYS = 16


@dataclass(frozen=True)
class OwnGateway:
    url: str
    key_file: str
    subs: frozenset


class Bad(ValueError):
    """The configuration's `own_gateway` is not one."""


def gateway_of(raw, path_of, sub_re) -> OwnGateway:
    """The configuration's `own_gateway`: {url, key_file, subs}, or Bad."""
    if not isinstance(raw, dict) or set(raw) != {"url", "key_file", "subs"}:
        raise Bad("`own_gateway` has exactly: url, key_file, subs")
    if not isinstance(raw["url"], str) or not re.fullmatch(r"https://[a-z0-9.-]{1,200}(:[0-9]{1,5})?(/[A-Za-z0-9._~-]{1,60}){0,4}", raw["url"]):
        raise Bad("`own_gateway.url` is an https address with no trailing slash")
    subs = raw["subs"]
    if not isinstance(subs, list) or not 1 <= len(subs) <= 20 or not all(isinstance(s, str) and sub_re.fullmatch(s) for s in subs):
        raise Bad("`own_gateway.subs` lists 1 to 20 account ids")
    return OwnGateway(raw["url"], path_of(raw["key_file"], "own_gateway.key_file"), frozenset(subs))


def check_key(data) -> dict | None:
    """{key, name} to register, or {key, remove: true}; None when it is neither."""
    if not isinstance(data, dict) or not isinstance(data.get("key"), str) or not KEY_RE.fullmatch(data["key"]):
        return None
    if set(data) == {"key", "remove"} and data["remove"] is True:
        return {"key": data["key"], "remove": True}
    if set(data) == {"key", "name"} and isinstance(data["name"], str) and NAME_RE.fullmatch(data["name"]):
        return {"key": data["key"], "name": data["name"], "remove": False}
    return None


def live(conn, tenant_id: str) -> list:
    rows = conn.execute("SELECT key, name, added_at FROM handoff_key WHERE tenant_id = %s AND removed_at IS NULL ORDER BY added_at, key",
                        (tenant_id,)).fetchall()
    return [{"key": key, "name": name, "added_at": added_at} for key, name, added_at in rows]


def change(conn, tenant_id: str, sub: str, wanted: dict, now) -> str:
    """Registers or removes one key: "registered", "kept" (there already), "removed", "absent" or "full"."""
    # One change of a company's list at a time, so two computers set up at once never pass the most it may have.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"handoff_key:{tenant_id}",))
    held = {row["key"]: row["name"] for row in live(conn, tenant_id)}
    if wanted["remove"]:
        if wanted["key"] not in held:
            return "absent"
        conn.execute("UPDATE handoff_key SET removed_by = %s, removed_at = %s WHERE tenant_id = %s AND key = %s", (sub, now, tenant_id, wanted["key"]))
        return "removed"
    if wanted["key"] in held:
        return "kept"
    if len(held) >= MAX_KEYS:
        return "full"
    conn.execute("INSERT INTO handoff_key (tenant_id, key, name, added_by, added_at) VALUES (%s, %s, %s, %s, %s) "
                 "ON CONFLICT (tenant_id, key) DO UPDATE SET name = EXCLUDED.name, added_by = EXCLUDED.added_by, added_at = EXCLUDED.added_at, "
                 "removed_by = NULL, removed_at = NULL", (tenant_id, wanted["key"], wanted["name"], sub, now))
    return "registered"
