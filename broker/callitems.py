"""What VECTOR's desk hears while the call is on, as the session store's
`call.item` (docs/desk.md, "Heard in the call"; the store's sessions/calls.py).

The desk keeps the call's words on its own machine. Every minute or so a pass
of the lab's own model over them adds, refines or withdraws items, and the
desk sends each change here, on its session grant (`POST /v1/session/call-item`).
The broker writes it into the call's standing session `call:<YYYY-MM-DD>` as
the store's `relay` writer with the adapter `call`, the only writer the store
lets write a call's events. It does this at once, not through the tick, so the
call's page follows the call within seconds.

What the desk sends is metadata only, never the call's words. The broker
checks:
- the shape of the item;
- that the identity names the desk's own run (`live/<run>.<attempt>/<n>` for
  what the pass heard, `desk/<run>.<attempt>/<1..3>` for an ask it handed to
  the tick);
- that the call's date is within a day of now: the grant names no date, and a
  desk run is one call that is on now.

At most MAX_PER_RUN changes a desk run. The same item with the same content
twice is sent once. The item is never logged.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timezone

__all__ = ["parse_item", "CallItems", "call_item_event", "MAX_PER_RUN", "OLDER_STORE_REASONS", "ITEM_TYPES", "STATES"]

MAX_PER_RUN = 1200
MAX_BODY_BYTES = 4 * 1024
# The store's own sets (sessions/calls.py), with `withdrawn` (agents #361).
ITEM_TYPES = ("decision", "action", "automation", "open_question", "manual", "suggested", "highlight", "ask")
STATES = ("said", "proposed", "ticketed", "founders", "recorded", "started", "never", "withdrawn")
# What a store from before the desk's items refuses them with, as its receipt
# says: before calls at all (migration 025) `type_not_known`; before `live/…`
# items and `withdrawn` (#361) these two. The desk is told the store is older
# and keeps the items on its own screen.
OLDER_STORE_REASONS = ("type_not_known", "call_item_key_names_another_item", "payload.state_not_known")
_DATE_RE = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
_LIVE_RE = re.compile(r"(live)/([0-9]{1,15})\.([0-9]{1,4})/([1-9][0-9]{0,3})|(desk)/([0-9]{1,15})\.([0-9]{1,4})/([1-3])")
_REF_RE = re.compile(r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}|[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_RULE_RE = re.compile(r"[a-z0-9._-]{1,60}")
_URL_RE = re.compile(r"https://[^\s<>\"]{1,500}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_TEXT = {"title": 120, "owner": 80, "due": 60}


def _text(value, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError
    cleaned = " ".join(_CONTROL.sub(" ", value).split())[:limit]
    return cleaned or None


def parse_item(body: bytes) -> tuple[str, dict] | None:
    """(the call's date, the item) from `{"date": "YYYY-MM-DD", "item":
    {"identity", "type", "title", "owner", "due", "outward", "state", "ref",
    "url", "rule"}}`, each field held to the store's shape, or None."""
    if not body or len(body) > MAX_BODY_BYTES:
        return None
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != {"date", "item"} or not isinstance(data["item"], dict):
        return None
    date, raw = data["date"], data["item"]
    if not isinstance(date, str) or not _DATE_RE.fullmatch(date):
        return None
    if set(raw) - {"identity", "type", "title", "owner", "due", "outward", "state", "ref", "url", "rule"}:
        return None
    if not isinstance(raw.get("identity"), str) or not _LIVE_RE.fullmatch(raw["identity"]):
        return None
    if raw.get("type") not in ITEM_TYPES or raw.get("state") not in STATES or not isinstance(raw.get("outward", False), bool):
        return None
    try:
        item = {"identity": raw["identity"], "type": raw["type"], "title": _text(raw.get("title"), _TEXT["title"]),
                "owner": _text(raw.get("owner"), _TEXT["owner"]), "due": _text(raw.get("due"), _TEXT["due"]), "outward": raw.get("outward", False),
                "state": raw["state"], "ref": None}
    except ValueError:
        return None
    if not item["title"]:
        return None
    for field, pattern in (("ref", _REF_RE), ("url", _URL_RE), ("rule", _RULE_RE)):
        value = raw.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return None
        item[field] = value
    return date, item


def run_of(identity: str) -> tuple[str, str]:
    """The run and attempt an item's identity names."""
    found = _LIVE_RE.fullmatch(identity)
    return (found.group(2), found.group(3)) if found.group(1) else (found.group(6), found.group(7))


def date_is_now(date: str, now: float) -> bool:
    """A call that is on now: its date is yesterday, today or tomorrow in UTC
    (a call in the evening in California is the next day in UTC)."""
    day = datetime.fromtimestamp(now, timezone.utc).date()
    try:
        wanted = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        return False
    return abs((wanted - day).days) <= 1


def call_item_event(date: str, item: dict, run_id: str, run_attempt: str, now_iso: str) -> dict:
    """The store's `call.item`, keyed by what it says (sessions/calls.py
    KEY_RE), so the same item with the same content is one event."""
    payload = {k: v for k, v in item.items() if v is not None or k in ("owner", "due", "ref")}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()
    return {"type": "call.item", "session": {"anchor": f"call:{date}", "kind": "call", "title": f"Founders' call of {date}"},
            "occurred_at": now_iso, "actor": {"kind": "vector", "id": f"desk-{run_id}.{run_attempt}"},
            "source": {"adapter": "call", "key": f"call/{date}/item/{item['identity'].replace('/', '-')}/{digest}"},
            "class": "index", "payload": payload}


class CallItems:
    """Per desk run: how many changes it sent, and the last content of each
    item (the same content again is not sent again)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._runs: dict = {}           # (business, run, attempt) -> {"count": n, "last": {identity: digest}, "older": reason}

    def admit(self, business: str, run_id: str, run_attempt: str, event: dict) -> str:
        """"send", "same" (already sent with this content), "full" or
        "older_store" (the store said so earlier this run)."""
        identity, key = event["payload"]["identity"], event["source"]["key"]
        with self._lock:
            mine = self._runs.setdefault((business, run_id, run_attempt), {"count": 0, "last": {}, "older": None})
            # A store before calls refuses every item; one before #361, only
            # what the pass heard (`live/…`) and `withdrawn`.
            if mine["older"] and (mine["older"] == "type_not_known" or identity.startswith("live/") or event["payload"]["state"] == "withdrawn"):
                return "older_store"
            if mine["last"].get(identity) == key:
                return "same"
            if mine["count"] >= MAX_PER_RUN:
                return "full"
            mine["count"] += 1
            return "send"

    def sent(self, business: str, run_id: str, run_attempt: str, event: dict) -> None:
        with self._lock:
            self._runs.setdefault((business, run_id, run_attempt), {"count": 0, "last": {}, "older": None})["last"][event["payload"]["identity"]] = \
                event["source"]["key"]

    def older(self, business: str, run_id: str, run_attempt: str, reason: str) -> None:
        with self._lock:
            self._runs.setdefault((business, run_id, run_attempt), {"count": 0, "last": {}, "older": None})["older"] = reason

    def older_reason(self, business: str, run_id: str, run_attempt: str) -> str | None:
        with self._lock:
            return (self._runs.get((business, run_id, run_attempt)) or {}).get("older")
