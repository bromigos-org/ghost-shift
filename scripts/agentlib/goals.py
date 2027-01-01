"""A business's goals: `goals.md` in the control repository (docs/goals.md).

What the business is for and what this quarter is about, in a fixed shape
the jobs can read and cite: the roadmap planner ties every ticket it
proposes to one of these, and nothing a job writes may change them. Only
the owner does: a change arrives as a draft pull request (kind
`goal-change`, agentlib/goalsdraft.py) and merges on his yes, the path a
drafted job takes.

    ---
    status: draft            # draft | approved (the owner's yes makes it approved)
    owner: <GitHub login>
    quarter: 2026-Q4
    reviewed: 2026-11-29     # the day the owner last said yes
    order: [O4, O2]          # optional: the owner's goals, first one first (agentlib/worth.py)
    decision: "..."          # optional: the owner's words that made it so, one line, with the day
    ---
    # Goals

    ## North star
    - G1: <what the business is for, one line>

    ## Objectives
    - O1 (G1): <this quarter's objective>. Check: <how anyone can tell it is met>

    ## Non-goals
    - N1: <what we deliberately do not do>

    ## Standing priorities
    - P1: <a rule that holds whatever the objectives are>

Parsed strictly: the four sections, each once and in this order, and
nothing else but blank lines and the one title; every item one line, its
id unique, an objective naming a north star that is there and carrying
exactly one ` Check: `. An unknown key, a stray line or a duplicate id is
an error, never mended. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from . import miniyaml
from .config import repo_root

__all__ = ["Goals", "Item", "GoalsError", "parse", "load", "render", "SECTIONS", "PATH", "STATUSES", "MAX_TEXT"]

PATH = "goals.md"
STATUSES = ("draft", "approved")
# (key, heading, id letter, at least, at most)
SECTIONS = (("north_star", "North star", "G", 1, 5), ("objectives", "Objectives", "O", 1, 24), ("non_goals", "Non-goals", "N", 0, 12),
            ("priorities", "Standing priorities", "P", 0, 12))
MAX_TEXT = 300
_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_QUARTER = re.compile(r"^[0-9]{4}-Q[1-4]$")
_ITEM = re.compile(r"^- ([GONP])([1-9][0-9]?)(?: \((G[1-9][0-9]?)\))?: (.+)$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class GoalsError(ValueError):
    pass


@dataclass(frozen=True)
class Item:
    id: str                 # G1, O3, N2, P1
    text: str
    goal: str = ""          # an objective's north star
    check: str = ""         # an objective's measurable check

    def line(self) -> str:
        if self.id.startswith("O"):
            return f"- {self.id} ({self.goal}): {self.text} Check: {self.check}"
        return f"- {self.id}: {self.text}"


@dataclass(frozen=True)
class Goals:
    status: str
    owner: str
    quarter: str
    reviewed: date
    north_star: tuple = ()
    objectives: tuple = ()
    non_goals: tuple = ()
    priorities: tuple = ()
    decision: str = ""      # the owner's words that made it so (one line); '' when none is quoted
    order: tuple = ()       # the ids of objectives or north stars, first one first; () until the owner has put them in order
    extra: dict = field(default_factory=dict)

    def items(self) -> list:
        return [*self.north_star, *self.objectives, *self.non_goals, *self.priorities]

    def get(self, item_id: str) -> Item | None:
        return next((item for item in self.items() if item.id == item_id), None)


def _text(value: str, where: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= MAX_TEXT or _CONTROL.search(value) or "<!--" in value or "-->" in value:
        raise GoalsError(f"{where}: one line of 1 to {MAX_TEXT} characters, no HTML comment")
    return value


def parse(text: str) -> Goals:
    try:
        meta, body = miniyaml.split_front_matter(text)
    except miniyaml.YamlError as error:
        raise GoalsError(f"goals.md: {error}") from error
    extra = sorted(set(meta) - {"status", "owner", "quarter", "reviewed", "order", "decision"})
    if extra:
        raise GoalsError(f"goals.md: unknown key(s): {', '.join(extra)}")
    status, owner, quarter, reviewed = (meta.get(key) for key in ("status", "owner", "quarter", "reviewed"))
    if status not in STATUSES:
        raise GoalsError("goals.md: `status` is draft or approved")
    if not isinstance(owner, str) or not _LOGIN.match(owner):
        raise GoalsError("goals.md: `owner` is a GitHub login")
    if not isinstance(quarter, str) or not _QUARTER.match(quarter):
        raise GoalsError("goals.md: `quarter` is YYYY-Qn")
    try:
        reviewed_day = datetime.strptime(reviewed if isinstance(reviewed, str) else "", "%Y-%m-%d").date()
    except ValueError:
        raise GoalsError('goals.md: `reviewed` is a day, "YYYY-MM-DD" in quotes') from None

    found: dict = {key: [] for key, *_ in SECTIONS}
    headings = {f"## {heading}": key for key, heading, *_ in SECTIONS}
    order, current, title = [], None, False
    for number, raw in enumerate(body.replace("\r\n", "\n").split("\n"), 1):
        line = raw.rstrip()
        where = f"goals.md body line {number}"
        if not line:
            continue
        if line == "# Goals" and not title and current is None:
            title = True
            continue
        if line in headings:
            key = headings[line]
            if key in order:
                raise GoalsError(f"{where}: the section `{line[3:]}` is there twice")
            order.append(key)
            current = key
            continue
        match = _ITEM.match(line)
        if not match or current is None:
            raise GoalsError(f"{where}: not a section heading or an item (`- <id>: <text>`)")
        letter, number_, goal, rest = match.groups()
        key, heading, want, *_ = next(section for section in SECTIONS if section[0] == current)
        if letter != want:
            raise GoalsError(f"{where}: an item of `{heading}` has an id starting with {want}")
        item_id = f"{letter}{number_}"
        if key == "objectives":
            if not goal or rest.count(" Check: ") != 1:
                raise GoalsError(f"{where}: an objective is `- O<n> (G<n>): <objective> Check: <how anyone can tell>`")
            objective, check = rest.split(" Check: ")
            found[key].append(Item(item_id, _text(objective, where), goal, _text(check, where)))
        else:
            if goal:
                raise GoalsError(f"{where}: only an objective names a north star")
            found[key].append(Item(item_id, _text(rest, where)))
    if not title:
        raise GoalsError("goals.md: the body starts with `# Goals`")
    if order != [key for key, *_ in SECTIONS if key in order] or set(order) != {key for key, *_ in SECTIONS}:
        raise GoalsError("goals.md: the sections are North star, Objectives, Non-goals, Standing priorities, each once, in that order")
    ids = [item.id for items in found.values() for item in items]
    twice = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
    if twice:
        raise GoalsError(f"goals.md: id(s) used twice: {', '.join(twice)}")
    for key, heading, _letter, low, high in SECTIONS:
        if not low <= len(found[key]) <= high:
            raise GoalsError(f"goals.md: `{heading}` has {low} to {high} items")
    stars = {item.id for item in found["north_star"]}
    for item in found["objectives"]:
        if item.goal not in stars:
            raise GoalsError(f"goals.md: {item.id} names {item.goal}, which is not a north star")
    order_ = meta.get("order", [])
    if not isinstance(order_, list) or not all(isinstance(goal, str) for goal in order_) or len(set(order_)) != len(order_):
        raise GoalsError("goals.md: `order` is a list of ids, each once, like [O4, O2]")
    stray = [goal for goal in order_ if goal not in stars | {item.id for item in found["objectives"]}]
    if stray:
        raise GoalsError(f"goals.md: `order` names {', '.join(stray)}, which is not an objective or a north star here")
    decision = meta.get("decision", "")
    if not isinstance(decision, str) or "\n" in decision or len(decision) > MAX_TEXT or _CONTROL.search(decision):
        raise GoalsError(f"goals.md: `decision` is one line of at most {MAX_TEXT} characters, in quotes")
    return Goals(status, owner, quarter, reviewed_day, *(tuple(found[key]) for key, *_ in SECTIONS), order=tuple(order_), decision=decision)


def load(path: str | None = None) -> Goals | None:
    """This repository's goals.md, or None when there is none."""
    path = path or os.path.join(repo_root(), PATH)
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return None
    return parse(text)


def render(goals: Goals) -> str:
    """goals.md as `parse` reads it, from a Goals."""
    lines = ["---", f"status: {goals.status}", f"owner: {goals.owner}", f"quarter: {goals.quarter}", f'reviewed: "{goals.reviewed.isoformat()}"',
             *([f"order: [{', '.join(goals.order)}]"] if goals.order else []),
             *([f"decision: {json.dumps(goals.decision, ensure_ascii=False)}"] if goals.decision else []), "---",
             "# Goals", ""]
    for key, heading, *_ in SECTIONS:
        lines.append(f"## {heading}")
        lines += [item.line() for item in getattr(goals, key)]
        lines.append("")
    return "\n".join(lines)
