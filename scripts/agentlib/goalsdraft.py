"""A change to the business's goals, drafted for the owner's yes (docs/goals.md,
"Changing the goals").

Only the owner changes goals.md. His words (the lead's two readings of his
chat, or the direction bar) become a start request of kind `goal-change`
for the control repository's `goals.md`, whose body is one JSON object, the
*edit*:

    {"goals_edit": 1, "action": "add" | "change" | "remove" | "approve" | "quarter" | "order",
     "section": "north_star" | "objectives" | "non_goals" | "priorities",
     "id": "O3", "text": "...", "check": "...", "goal": "G1", "quarter": "2027-Q1",
     "order": ["O4", "O2"]}

    add      `section` and `text` (an objective also `check` and `goal`);
             the next free id of that section is given to it
    change   `id`, and at least one of `text`, `check`, `goal`
    remove   `id` (a north star an objective still names cannot go)
    approve  nothing else: the file as it is, approved
    quarter  `quarter`: the quarter the objectives are for
    order    `order`: the goals in his order, first one first; the ones he
             leaves out come after them (agentlib/worth.py gives the weights)

The tick makes the new goals.md from the edit and the file on the default
branch (agentlib/goals.py parses it), opens a pull request in the control
repository, and merges it only on the owner's signed yes to that exact file
(the same steps as a drafted job: scripts/act.py `draft_schedule`,
`merge_schedule`). A merged change is his yes, so the file it makes says
`status: approved` and `reviewed:` the day it was drafted. Deterministic and
strict: an unknown key or a value of the wrong kind is refused.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from datetime import date

from . import goals as goals_mod

__all__ = ["DraftError", "ACTIONS", "PATH", "parse_edit", "apply", "check", "make", "branch_name", "branch_prefix", "sha256", "preview",
           "path_of", "id_of_path", "title", "merge_title", "COMMIT_MESSAGE", "DRAFT_RULE", "MERGE_RULE"]

PATH = goals_mod.PATH
ACTIONS = ("add", "change", "remove", "approve", "quarter", "order")
DRAFT_RULE, MERGE_RULE = "goals.draft", "goals.merge"
COMMIT_MESSAGE = "Goals draft for the owner's yes (the lead's request {request})"
_SECTIONS = {key: (heading, letter) for key, heading, letter, _low, _high in goals_mod.SECTIONS}
_ID = re.compile(r"^[GONP][1-9][0-9]?$")
_QUARTER = re.compile(r"^[0-9]{4}-Q[1-4]$")


class DraftError(ValueError):
    """The edit cannot be made. `rule` is the Lead ledger's word for it."""

    def __init__(self, rule: str, message: str):
        super().__init__(message)
        self.rule = rule


def path_of(_goals_id: str = "goals") -> str:
    return PATH


def id_of_path(path: str) -> str | None:
    return "goals" if path == PATH else None


def branch_prefix(_goals_id: str = "goals") -> str:
    return "goals-draft/"


def branch_name(goals_id: str, request_id: str) -> str:
    return branch_prefix(goals_id) + request_id[:8]


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def parse_edit(body: str) -> dict:
    """The start request's body as an edit, strictly."""
    try:
        data = json.loads(body, object_pairs_hook=_pairs, parse_constant=lambda _c: (_ for _ in ()).throw(ValueError("constant")))
    except ValueError:
        raise DraftError("goals-invalid", "the body is not one JSON object") from None
    if not isinstance(data, dict) or data.get("goals_edit") != 1 or isinstance(data.get("goals_edit"), bool):
        raise DraftError("goals-invalid", "the body is not a goals edit (goals_edit: 1)")
    extra = sorted(set(data) - {"goals_edit", "action", "section", "id", "text", "check", "goal", "quarter", "order"})
    if extra:
        raise DraftError("goals-invalid", f"unknown key(s) in the edit: {', '.join(extra)}")
    action = data.get("action")
    if action not in ACTIONS:
        raise DraftError("goals-invalid", f"`action` is one of {', '.join(ACTIONS)}")
    given = {key for key in ("section", "id", "text", "check", "goal", "quarter", "order") if key in data}
    needed = {"add": {"section", "text"}, "change": {"id"}, "remove": {"id"}, "approve": set(), "quarter": {"quarter"}, "order": {"order"}}[action]
    allowed = {"add": {"section", "text", "check", "goal"}, "change": {"id", "text", "check", "goal"}, "remove": {"id"}, "approve": set(),
               "quarter": {"quarter"}, "order": {"order"}}[action]
    if needed - given or given - allowed:
        raise DraftError("goals-invalid", f"`{action}` takes {', '.join(sorted(allowed)) or 'nothing else'}")
    if action == "change" and not given & {"text", "check", "goal"}:
        raise DraftError("goals-invalid", "`change` changes at least one of text, check, goal")
    out = {"action": action, "id": "goals"}
    if "section" in data:
        if data["section"] not in _SECTIONS:
            raise DraftError("goals-invalid", f"`section` is one of {', '.join(_SECTIONS)}")
        out["section"] = data["section"]
    if "id" in data:
        if not isinstance(data["id"], str) or not _ID.match(data["id"]):
            raise DraftError("goals-invalid", "`id` is an item's id, like O3")
        out["item"] = data["id"]
    for key in ("text", "check"):
        if key in data:
            if not isinstance(data[key], str):
                raise DraftError("goals-invalid", f"`{key}` is text")
            try:
                out[key] = goals_mod._text(data[key], key)
            except goals_mod.GoalsError as error:
                raise DraftError("goals-invalid", str(error)) from None
    if "goal" in data:
        if not isinstance(data["goal"], str) or not re.match(r"^G[1-9][0-9]?$", data["goal"]):
            raise DraftError("goals-invalid", "`goal` is a north star's id, like G1")
        out["goal"] = data["goal"]
    if "quarter" in data:
        if not isinstance(data["quarter"], str) or not _QUARTER.match(data["quarter"]):
            raise DraftError("goals-invalid", "`quarter` is YYYY-Qn")
        out["quarter"] = data["quarter"]
    if "order" in data:
        asked = data["order"]
        if (not isinstance(asked, list) or not 1 <= len(asked) <= 20 or not all(isinstance(goal, str) and re.match(r"^[GO][1-9][0-9]?$", goal) for goal in asked)
                or len(set(asked)) != len(asked)):
            raise DraftError("goals-invalid", "`order` is a list of objectives' or north stars' ids, each once")
        out["order"] = tuple(asked)
    if action == "add" and out["section"] == "objectives" and not {"check", "goal"} <= set(out):
        raise DraftError("goals-invalid", "a new objective has a `check` and a `goal`")
    if action == "add" and out["section"] != "objectives" and {"check", "goal"} & set(out):
        raise DraftError("goals-invalid", "only an objective has a `check` and a `goal`")
    return out


def _section_of(item_id: str) -> str:
    return next(key for key, (_heading, letter) in _SECTIONS.items() if letter == item_id[0])


def apply(edit: dict, current: str | None, today: date) -> str:
    """goals.md after the edit, approved as of `today` (it merges only on
    the owner's yes). `current` is the file on the default branch."""
    if current is None:
        raise DraftError("goals-missing", "there is no goals.md on the default branch to change")
    try:
        held = goals_mod.parse(current)
    except goals_mod.GoalsError as error:
        raise DraftError("goals-invalid", f"goals.md on the default branch does not load: {error}") from None
    sections = {key: list(getattr(held, key)) for key in _SECTIONS}
    action = edit["action"]
    if action == "add":
        key = edit["section"]
        letter = _SECTIONS[key][1]
        used = {int(item.id[1:]) for item in sections[key]}
        number = next(n for n in range(1, 100) if n not in used)
        sections[key].append(goals_mod.Item(f"{letter}{number}", edit["text"], edit.get("goal", ""), edit.get("check", "")))
    elif action in ("change", "remove"):
        key = _section_of(edit["item"])
        index = next((i for i, item in enumerate(sections[key]) if item.id == edit["item"]), None)
        if index is None:
            raise DraftError("goals-missing", f"goals.md has no {edit['item']}")
        if action == "remove":
            if key == "north_star" and any(objective.goal == edit["item"] for objective in sections["objectives"]):
                raise DraftError("goals-invalid", f"an objective still names {edit['item']}: change or remove it first")
            del sections[key][index]
        else:
            item = sections[key][index]
            if {"check", "goal"} & set(edit) and key != "objectives":
                raise DraftError("goals-invalid", "only an objective has a `check` and a `goal`")
            sections[key][index] = dataclasses.replace(item, **{k: edit[k] for k in ("text", "check", "goal") if k in edit})
    quarter = edit.get("quarter", held.quarter)
    # A goal taken out leaves the order too.
    order = edit.get("order", tuple(goal for goal in held.order if not (action == "remove" and goal == edit["item"])))
    # A drafted change is a new yes: the words quoted for the one before do not stand for it.
    made = dataclasses.replace(held, status="approved", reviewed=today, quarter=quarter, order=tuple(order), decision="", **{key: tuple(items) for key, items in sections.items()})
    text = goals_mod.render(made)
    check("goals", text)
    return text


def check(_goals_id: str, text: str) -> goals_mod.Goals:
    try:
        return goals_mod.parse(text)
    except goals_mod.GoalsError as error:
        raise DraftError("goals-invalid", str(error)) from None


def make(edit: dict, current: str | None, today: date) -> tuple:
    """(the new file, the goals it loads as, notes, None): the shape of
    agentlib/scheduledraft.py `make`, so the tick drafts both the same way."""
    text = apply(edit, current, today)
    return text, check("goals", text), [], None


def title(edit: dict) -> str:
    return f"Goals {edit['action']}" + (f": {edit['item']}" if edit.get("item") else (f": {edit['section']}" if edit.get("section") else ""))


def merge_title(action: str, number: int) -> str:
    return f"Goals {action or 'change'} (#{number})"


def preview(edit: dict, made: goals_mod.Goals, _timezone: str = "", notes=(), _model=None) -> str:
    """The pull request's text: what changes, in plain words. The item's
    text is in a code span; nothing else a person or a model worded."""
    def span(text: str) -> str:
        return "`" + text.replace("`", "'") + "`"

    action = edit["action"]
    if action == "add":
        added = [item for item in getattr(made, edit["section"]) if item.text == edit["text"]][-1:]
        what = f"**Add** {added[0].id if added else ''} to {_SECTIONS[edit['section']][0]}: {span(edit['text'])}"
    elif action == "change":
        what = f"**Change** {edit['item']}: " + "; ".join(f"{key} {span(edit[key])}" for key in ("text", "check", "goal") if key in edit)
    elif action == "remove":
        what = f"**Remove** {edit['item']}"
    elif action == "order":
        what = "**Put the goals in order**, first one first: " + "; ".join(f"{goal} {span(made.get(goal).text)}" for goal in edit["order"])
    elif action == "quarter":
        what = f"**Set the quarter** to {span(edit['quarter'])}"
    else:
        what = "**Approve** the goals as they are"
    lines = [what, "", f"After it: {len(made.north_star)} north star(s), {len(made.objectives)} objective(s) for {made.quarter}, "
             f"{len(made.non_goals)} non-goal(s), {len(made.priorities)} standing priorities; approved on your yes."]
    lines += ["", *notes] if notes else []
    lines += ["", "Drafted by the lead for the owner; it merges only on the owner's yes, answered in the Command Center."]
    return "\n".join(lines)
