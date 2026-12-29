"""A change to the business's goals, through VECTOR (docs/goals.md,
"Changing the goals").

The owner asks VECTOR to change the goals ("add an objective: …", "drop
N3", "the goals look right"). Both readings of his words must say it is
about the goals (kind `goal-change`); then both are asked for the change,
against the goals as the status feed shows them, and must agree on the
action, the section or the item, the north star and the quarter, or nothing
is drafted. The lead leaves a start request of kind `goal-change` for the
control repository's goals.md whose body is a goals edit
(scripts/agentlib/goalsdraft.py); the tick turns it into a pull request and
never merges it without the owner's yes, asked on a card when the tick
reports the draft. The tick checks the file; this module only reads the
words. Standard library only.
"""

from __future__ import annotations

import hashlib
import re

GOALS_KIND = "goal-change"
GOALS_PATH = "goals.md"
GOAL_KEYS = {"action", "section", "id", "text", "check", "goal", "quarter", "order"}
ACTIONS = ("add", "change", "remove", "approve", "quarter", "order")
SECTIONS = ("north_star", "objectives", "non_goals", "priorities")
_ID = re.compile(r"[GONP][1-9][0-9]?")
_GOAL = re.compile(r"G[1-9][0-9]?")
_QUARTER = re.compile(r"[0-9]{4}-Q[1-4]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
CARD_DAYS = 7
VERBS = {"add": "Add", "change": "Change", "remove": "Remove", "approve": "Approve", "quarter": "Set the quarter of", "order": "Put in order"}
WORDS = {"north_star": "a north star", "objectives": "an objective", "non_goals": "a non-goal", "priorities": "a standing priority"}


def one_line(text, limit: int) -> str:
    return " ".join(str(text).split())[:limit]


def goals_of(feed: dict | None) -> dict | None:
    """{status, quarter, items: {id: {text, goal}}} from the status feed's
    `goals`, or None when the feed has none."""
    block = (feed or {}).get("goals")
    if not isinstance(block, dict) or not isinstance(block.get("items"), list):
        return None
    items = {}
    for entry in block["items"][:60]:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and _ID.fullmatch(entry["id"]):
            items[entry["id"]] = {"text": one_line(entry.get("text") or "", 300), "goal": entry.get("goal") if isinstance(entry.get("goal"), str) else ""}
    return {"status": one_line(block.get("status") or "", 20), "quarter": one_line(block.get("quarter") or "", 10), "items": items}


def listing(goals: dict) -> str:
    return "\n".join(f"- {item_id}{' (' + info['goal'] + ')' if info['goal'] else ''}: {info['text']}" for item_id, info in goals["items"].items()) or "(none)"


def _text(value, high: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= high or _CONTROL.search(value) or "<!--" in value or "-->" in value:
        raise ValueError("text")
    return one_line(value, high)


def parse_goal_reading(data: dict | None, goals: dict) -> dict | None:
    """One reading of the change (the strict object, already parsed with
    exactly GOAL_KEYS), checked field by field against the goals it was
    read against; None if not one. Fields an action does not use must be
    null."""
    if not isinstance(data, dict) or set(data) != GOAL_KEYS or data["action"] not in ACTIONS:
        return None
    action = data["action"]
    out = {key: None for key in GOAL_KEYS}
    out["action"] = action
    try:
        out["text"], out["check"] = _text(data["text"], 300), _text(data["check"], 300)
    except ValueError:
        return None
    if data["section"] is not None and data["section"] not in SECTIONS:
        return None
    out["section"] = data["section"]
    if data["id"] is not None and (not isinstance(data["id"], str) or not _ID.fullmatch(data["id"]) or data["id"] not in goals["items"]):
        return None
    out["id"] = data["id"]
    if data["goal"] is not None and (not isinstance(data["goal"], str) or not _GOAL.fullmatch(data["goal"]) or data["goal"] not in goals["items"]):
        return None
    out["goal"] = data["goal"]
    if data["quarter"] is not None and (not isinstance(data["quarter"], str) or not _QUARTER.fullmatch(data["quarter"])):
        return None
    out["quarter"] = data["quarter"]
    order = data["order"]
    if order is not None and (not isinstance(order, list) or not 1 <= len(order) <= 20 or len(set(map(str, order))) != len(order)
                              or not all(isinstance(goal, str) and re.fullmatch(r"[GO][1-9][0-9]?", goal) and goal in goals["items"] for goal in order)):
        return None
    out["order"] = order
    wants = {"add": {"section", "text"}, "change": {"id"}, "remove": {"id"}, "approve": set(), "quarter": {"quarter"}, "order": {"order"}}[action]
    allows = {"add": {"section", "text", "check", "goal"}, "change": {"id", "text", "check", "goal"}, "remove": {"id"}, "approve": set(),
              "quarter": {"quarter"}, "order": {"order"}}[action]
    given = {key for key in GOAL_KEYS - {"action"} if out[key] is not None}
    if wants - given or given - allows:
        return None
    if action == "add" and (out["section"] == "objectives") != bool(out["check"] and out["goal"]):
        return None
    if action == "change" and not given & {"text", "check", "goal"}:
        return None
    return out


def agree(local: dict | None, frontier: dict | None) -> bool:
    """The two readings say the same change: the action, the section or
    the item, the north star and the quarter. The wording may differ (the
    frontier reading's is used)."""
    if local is None or frontier is None:
        return False
    return all(local[key] == frontier[key] for key in ("action", "section", "id", "goal", "quarter", "order"))


def edit_of(reading: dict) -> dict:
    """The goals edit the tick takes (scripts/agentlib/goalsdraft.py)."""
    edit = {"goals_edit": 1, "action": reading["action"]}
    for key in ("section", "id", "text", "check", "goal", "quarter", "order"):
        if reading[key] is not None:
            edit[key] = reading[key]
    return edit


def summary(edit: dict, goals: dict) -> str:
    action = edit["action"]
    if action == "add":
        return one_line(f"add {WORDS[edit['section']]}: {edit['text']}", 200)
    if action == "change":
        return one_line(f"change {edit['id']}" + (f" to: {edit['text']}" if edit.get("text") else "") + (f" (check: {edit['check']})" if edit.get("check") else ""), 200)
    if action == "remove":
        return one_line(f"remove {edit['id']}: {goals['items'].get(edit['id'], {}).get('text', '')}", 200)
    if action == "order":
        return one_line("put the goals in this order: " + "; ".join(f"{n}. {goals['items'].get(goal, {}).get('text', goal)[:60]}" for n, goal in enumerate(edit["order"], 1)), 200)
    if action == "quarter":
        return f"set the quarter to {edit['quarter']}"
    return "approve the goals as they are"


def line_of(edit: dict, goals: dict, company: str) -> str:
    return one_line(f"Drafting for your yes ({company}): {summary(edit, goals)}. A card asks you once the pull request is up; nothing changes "
                    "until you say yes.", 600)


def card_event(business: str, request_id: str, preview: dict, pr: dict, now_iso: str, expires_iso: str) -> dict:
    """The request that asks the owner's yes to a goals draft, in the
    draft's session (`lead:<request id>`). Owners only answer it."""
    key = hashlib.sha256(f"goals.card.v1|{business}|{request_id}".encode()).hexdigest()[:32]
    payload = {
        "category": "direction", "question": one_line(f"Goals: {preview['summary']}?", 200),
        "detail": one_line(f"{preview['summary']} ({preview['company']}). Goals are changed only on your yes; the pull request holds the whole file.", 1000),
        "scope": one_line(f"Merge the pull request #{pr.get('number')} in {pr.get('repo')}: goals.md", 200),
        "why": "You asked for this change to the goals; nothing changes until you say yes.",
        "options": [{"id": "yes", "label": "Yes, change the goals", "effect": "the tick merges exactly this file", "kind": "choose"},
                    {"id": "not_now", "label": "Not now", "effect": "nothing changes; the pull request stays for a person", "kind": "decline"}],
        "recommendation": None, "eligible": {"roles": ["owner"], "subs": []}, "continue": True, "expires_at": expires_iso,
    }
    return {"type": "request.opened", "session": {"anchor": f"lead:{request_id}", "kind": "fleet_task", "origin": "owner"}, "occurred_at": now_iso,
            "actor": {"kind": "lead", "id": f"lead-{business}"}, "source": {"adapter": "lead", "key": f"ask/{key}"}, "class": "work", "payload": payload}
