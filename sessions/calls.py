"""A founders' call, as events (docs/sessions.md, "Where work came from"):
what was said in it and where each ask stands (`call.item`), and the pages
VECTOR made in it (`call.page.made`, `call.page.updated`), each in the
call's standing session `call:<YYYY-MM-DD>` (kind `call`), written by the
relay alone with its adapter `call`, keyed by what it says so the same fact
twice is one event. They ride the store's change streams like every event,
so a call's page and the shared screen follow them without asking.

Metadata only: never the call's words (they stay in the business's tracker
or Meet), never a page's content (it stays in company storage).
"""

from __future__ import annotations

import re

__all__ = ["ITEM_TYPE", "PAGE_MADE", "PAGE_UPDATED", "TYPES", "ADAPTER", "ANCHOR_PREFIX", "KIND", "KEY_RE", "ITEM_TYPES", "STATES",
           "check_payload", "items", "pages"]

ITEM_TYPE, PAGE_MADE, PAGE_UPDATED = "call.item", "call.page.made", "call.page.updated"
TYPES = (ITEM_TYPE, PAGE_MADE, PAGE_UPDATED)
ADAPTER, ANCHOR_PREFIX, KIND = "call", "call:", "call"
# What was said (agentlib/wrapup.py TYPES), and an ask handed over in the call.
ITEM_TYPES = ("decision", "action", "automation", "open_question", "manual", "suggested", "highlight", "ask")
# Where an item stands: said (in the wrap-up, no ticket), proposed (filed for
# a person), ticketed (the tracker already had it), founders (an outward
# action, theirs), recorded (handed over in the call, written down for the
# tick), started (a ghost works on it), never (not filed, with why),
# withdrawn (heard while the call was on, then taken back in it).
STATES = ("said", "proposed", "ticketed", "founders", "recorded", "started", "never", "withdrawn")
_DATE = r"(20[0-9]{2}-[0-9]{2}-[0-9]{2})"
# `call/<date>/item/<the item's id>/<sha256 of the record>` and
# `call/<date>/page/<page name>/<sha256 of the record>`.
KEY_RE = re.compile(rf"call/{_DATE}/(item|page)/([A-Za-z0-9._-]{{1,80}})/[0-9a-f]{{64}}")
ANCHOR_RE = re.compile(rf"call:{_DATE}")
# An item's id: the wrap-up's line (`meeting-<date>-L0123`), an ask handed
# over in the call (`desk-<run>.<attempt>-<n>`), or an item the desk's live
# pass heard while the call was on (`live-<run>.<attempt>-<n>`, docs/desk.md
# "Heard in the call"; the account broker sets the run from the desk's grant).
IDENTITY_RE = re.compile(rf"meeting/{_DATE}/L[0-9]{{4,6}}|desk/[0-9]{{1,15}}\.[0-9]{{1,4}}/[1-9]|live/[0-9]{{1,15}}\.[0-9]{{1,4}}/[1-9][0-9]{{0,3}}")
PAGE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\.[a-z0-9]{1,5}")


def item_id(identity: str) -> str:
    """The key's part for an item: its identity with `/` as `-`."""
    return identity.replace("/", "-")


def check_payload(kind: str, payload: dict, anchor: str, key: str) -> str | None:
    """What a call's event must hold beyond the payload allowlist: the
    reason it is refused, in fixed words, or None."""
    found, at = KEY_RE.fullmatch(key.split("#", 1)[0]), ANCHOR_RE.fullmatch(anchor or "")
    if found is None or at is None or found.group(1) != at.group(1):
        return "call_key_names_another_call"
    if kind == ITEM_TYPE:
        identity = payload.get("identity")
        if found.group(2) != "item" or not isinstance(identity, str) or not IDENTITY_RE.fullmatch(identity) or item_id(identity) != found.group(3):
            return "call_item_key_names_another_item"
        if identity.startswith("meeting/") and identity.split("/")[1] != at.group(1):
            return "call_item_from_another_call"
        if payload.get("type") not in ITEM_TYPES or payload.get("state") not in STATES:
            return "call_item_not_valid"
        return None
    name = payload.get("name")
    if found.group(2) != "page" or not isinstance(name, str) or not PAGE_NAME_RE.fullmatch(name) or name != found.group(3):
        return "call_page_key_names_another_page"
    version = payload.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version <= 1000 or (kind == PAGE_MADE) != (version == 1):
        return "call_page_version_not_valid"
    if (kind == PAGE_UPDATED) != bool(payload.get("previous_sha256")):
        return "call_page_version_not_valid"
    return None


def _order(identity: str) -> tuple:
    """The record's lines first, in their order; then what was handed over
    and heard in the call, by run and number (`live/…/10` after `live/…/9`)."""
    kind, _, rest = identity.partition("/")
    numbers = tuple(int(n) for n in re.findall(r"[0-9]+", rest))
    return ({"meeting": 0, "desk": 1, "live": 2}.get(kind, 3), numbers, identity)


def items(conn, tenant_id: str, session_id: str) -> list:
    """Every item of a call, each as its latest event says (a refinement
    heard later in the call is the same item, corrected), in the order the
    call's record has them, then the ones from the call itself."""
    rows = conn.execute("SELECT DISTINCT ON (payload->>'identity') payload FROM event WHERE tenant_id = %s AND session_id = %s AND type = %s "
                        "ORDER BY payload->>'identity', seq DESC", (tenant_id, session_id, ITEM_TYPE)).fetchall()
    return sorted((dict(row[0]) for row in rows), key=lambda p: _order(str(p.get("identity", ""))))


def pages(conn, tenant_id: str, session_id: str) -> list:
    """Every page made in a call, its latest version first among its own,
    with each version's checksum (the page's history)."""
    rows = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND session_id = %s AND type IN (%s, %s) ORDER BY seq",
                        (tenant_id, session_id, PAGE_MADE, PAGE_UPDATED)).fetchall()
    out: dict = {}
    for (payload,) in rows:
        page = out.setdefault(payload["name"], {"name": payload["name"], "versions": []})
        page.update({k: payload.get(k) for k in ("title", "key", "version", "sha256", "kind")})
        if payload.get("page_id"):
            # A living page (docs/pages.md): its id, to open it and its work.
            page["page_id"] = payload["page_id"]
        page["versions"].append({"version": payload.get("version"), "sha256": payload.get("sha256"), "key": payload.get("key")})
    return list(out.values())
