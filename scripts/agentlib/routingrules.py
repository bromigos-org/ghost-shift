"""The engine's routing rules, read from one versioned file (ticket 1886,
control#2224; docs/how-it-works.md, "The routing rules").

scripts/agentlib/routing.yml holds every value that routes work: the rules
that choose a writer's family (their ids are the start line's `why=` codes),
the models and efforts a ticket may ask for (agentlib/writerpick.py), where
the lab's model may write (agentlib/labroute.py) and how many fallback models
a GPT writer may try (agentlib/writerfallback.py). Those modules take their
values from here, at import: a bad file stops every job that routes work
when it starts, with the line that is wrong (`RulesError`), never a guess or
a quiet default.

Each decision says which rule fired, by its id and the file's version:
`label(rule)` -> "rule lab_merges, routing v1". The shift doctor and a person
reading a start's reason can tell which rule sent work where, and a rollback
is a change to the file alone.

Standard library only (agentlib/miniyaml.py).
"""

from __future__ import annotations

import os
import re

from . import miniyaml

__all__ = ["VERSION", "PATH", "RulesError", "parse", "load", "RULES", "label", "rule_ids", "WHY_RULES"]

# The one version of the file this engine reads.
VERSION = 1
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "routing.yml")
# The writer rules the planner names on a start line (markers.WHY_CODES,
# and `lane` for `lane:<name>`): the file must explain each, and no more.
WHY_RULES = ("label", "lore", "keep", "second_try", "plan_room", "project", "lane", "weights", "only_ready")
CHOICE_RULES = ("ticket_model", "ticket_effort", "specialist", "default")
LAB_RULES = ("lab_default", "lab_trial", "lab_unproven", "lab_merges", "lab_shut")
KINDS = ("tests", "docs", "config")

_ID = re.compile(r"[a-z][a-z0-9_]{0,30}")
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_ROUTE = re.compile(r"[a-z][a-z0-9_]{0,14}\.[smlu]")


class RulesError(ValueError):
    pass


def _keys(where: str, value, wanted) -> dict:
    if not isinstance(value, dict):
        raise RulesError(f"{where} must be a mapping")
    missing = [key for key in wanted if key not in value]
    extra = [key for key in value if key not in wanted]
    if missing or extra:
        raise RulesError(f"{where}: " + "; ".join(([f"missing {', '.join(missing)}"] if missing else [])
                                                   + ([f"unknown {', '.join(extra)}"] if extra else [])))
    return value


def _words(where: str, value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise RulesError(f"{where} must be a sentence of 1 to 300 characters")
    return value.strip()


def _rules(where: str, value, ids) -> dict:
    """A mapping of rule id to its words: exactly `ids`, in any order."""
    value = _keys(where, value, ids)
    return {rule: _words(f"{where}.{rule}", value[rule]) for rule in value}


def _list(where: str, value, pattern=None, most: int = 40) -> tuple:
    if not isinstance(value, list) or not value or len(value) > most:
        raise RulesError(f"{where} must be a list of 1 to {most} items")
    for item in value:
        if not isinstance(item, str) or not item or (pattern is not None and not pattern.fullmatch(item)):
            raise RulesError(f"{where}: {item!r} is not allowed here")
    if len(set(value)) != len(value):
        raise RulesError(f"{where} names an item twice")
    return tuple(value)


def _count(where: str, value, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise RulesError(f"{where} must be a whole number from {low} to {high}")
    return value


def parse(text: str) -> dict:
    """The rules of one routing.yml text, checked whole; RulesError says
    what is wrong."""
    try:
        data = miniyaml.loads(text)
    except miniyaml.YamlError as error:
        raise RulesError(f"routing.yml does not parse: {error}") from None
    data = _keys("routing.yml", data, ("version", "writer_rules", "writer_choice", "lab_routes", "gpt_fallback"))
    if data["version"] != VERSION:
        raise RulesError(f"routing.yml is version {data['version']!r}; this engine reads version {VERSION} only")
    choice = _keys("writer_choice", data["writer_choice"], ("claude_models", "claude_efforts", "codex_efforts", "rules"))
    lab = _keys("lab_routes", data["lab_routes"], ("default", "min_starts", "starts_per_merge", "days", "kinds", "rules"))
    kinds = _keys("lab_routes.kinds", lab["kinds"], KINDS)
    if tuple(kinds) != KINDS:
        raise RulesError(f"lab_routes.kinds must be in the order {', '.join(KINDS)} (the first whose paths match wins)")
    fallback = _keys("gpt_fallback", data["gpt_fallback"], ("max_fallbacks",))
    return {
        "version": VERSION,
        "writer_rules": _rules("writer_rules", data["writer_rules"], WHY_RULES),
        "writer_choice": {
            "claude_models": _list("writer_choice.claude_models", choice["claude_models"], _NAME, 10),
            "claude_efforts": _list("writer_choice.claude_efforts", choice["claude_efforts"], _ID, 10),
            "codex_efforts": _list("writer_choice.codex_efforts", choice["codex_efforts"], _ID, 10),
            "rules": _rules("writer_choice.rules", choice["rules"], CHOICE_RULES),
        },
        "lab_routes": {
            "default": _list("lab_routes.default", lab["default"], _ROUTE, 20),
            "min_starts": _count("lab_routes.min_starts", lab["min_starts"], 1, 100),
            "starts_per_merge": _count("lab_routes.starts_per_merge", lab["starts_per_merge"], 1, 100),
            "days": _count("lab_routes.days", lab["days"], 1, 90),
            "kinds": {kind: {"paths": _list(f"lab_routes.kinds.{kind}.paths", _keys(f"lab_routes.kinds.{kind}", kinds[kind], ("paths", "words"))["paths"]),
                             "words": _list(f"lab_routes.kinds.{kind}.words", kinds[kind]["words"])}
                      for kind in KINDS},
            "rules": _rules("lab_routes.rules", lab["rules"], LAB_RULES),
        },
        "gpt_fallback": {"max_fallbacks": _count("gpt_fallback.max_fallbacks", fallback["max_fallbacks"], 0, 5)},
    }


def load(path: str = PATH) -> dict:
    """The rules in `path`; RulesError when it cannot be read or is wrong."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read(256 * 1024 + 1)
    except OSError as error:
        raise RulesError(f"the routing rules could not be read from {path}: {error.strerror}") from None
    if len(text) > 256 * 1024:
        raise RulesError("routing.yml is over 256 KB")
    return parse(text)


# Read once, when the engine starts: a bad file stops it here.
RULES = load()


def rule_ids() -> set:
    """Every rule id the file names."""
    return {*RULES["writer_rules"], *RULES["writer_choice"]["rules"], *RULES["lab_routes"]["rules"]}


def label(rule: str) -> str:
    """What a decision says of the rule that fired: "rule <id>, routing v<n>".
    A `lane:<name>` code is the `lane` rule."""
    base = "lane" if str(rule or "").startswith("lane:") else rule
    if base not in rule_ids():
        raise ValueError(f"no routing rule {rule!r}")
    return f"rule {rule}, routing v{RULES['version']}"
