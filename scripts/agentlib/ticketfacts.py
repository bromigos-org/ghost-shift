"""The facts behind a ticket's worth (agentlib/worth.py), read from its text
(docs/lead.md, "The facts on a ticket").

The lead's local model reads each open item twice, with different questions
(lead/facting.py), and sends one answer for both as a request of kind `words`,
decision `facts`:

    {"goal": "O3" | "upkeep" | "none", "quote": the ticket's own words that show it,
     "impact": "big" | "some" | "little" | "", "size": "S" | "M" | "L",
     "due": "2026-12-31" | "", "due_quote": the words that name the day | "",
     "waits": ["ACME-12"], "read": the fingerprint of what was read,
     "was": the facts' labels the item had then}

This module makes what is read (`entry`) and checks the answer (`check`): the
goal is one of goals.md's, the quotes are in the ticket, the day is the one the
quote names, what it waits on is named in its text, is open and makes no loop.
What fails is refused or left out; nothing is mended.

Pure: no clock, no network, no model. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date

from . import worth

__all__ = ["KEYS", "FactsError", "goals_of", "fingerprint", "entry", "labels_in", "complete", "added", "given_goal", "load_seed", "SEED", "parse", "check", "names_day", "words", "MIN_QUOTE"]

KEYS = {"goal", "quote", "impact", "size", "due", "due_quote", "waits", "read", "was"}
MIN_QUOTE, MAX_QUOTE, MAX_WAITS, TEXT = 12, 300, 5, 1200
_DAY = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")
_REF = re.compile(r"(?<![A-Za-z0-9-])[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}(?![A-Za-z0-9-])")
# Who filed it and how pressing somebody called it: never shown to the model, so neither moves its answer.
_HIDDEN = re.compile(r"(?im)^\W*(?:who raised it|raised by|filed by|asked by|reported by|priority|suggested priority|urgency)\b[^\n]*$")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")


SEED = "data/goal-seed.json"


def load_seed(path: str) -> dict:
    """{ref: goal} of the seed file (the backlog audit's goals), or {}."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    found = data.get("goals") if isinstance(data, dict) and data.get("schema") == 1 else None
    return {ref: goal for ref, goal in (found or {}).items() if isinstance(ref, str) and _REF.fullmatch(ref) and isinstance(goal, str)
            and worth.FACT_RE.fullmatch(f"goal:{goal}")} if isinstance(found, dict) else {}


class FactsError(ValueError):
    """The answer cannot count; the words say why."""


def _flat(text) -> str:
    return " ".join(str(text or "").split())


def _plain(text) -> str:
    """For finding a quote: one case, plain quotation marks, one space."""
    return _flat(str(text or "").translate({0x2018: "'", 0x2019: "'", 0x201c: '"', 0x201d: '"', 0x2013: "-", 0x2014: "-", 0x00a0: " "})).casefold()


def goals_of(goals) -> dict:
    """{id: text} a ticket can serve: the objectives, then the north stars."""
    return {item.id: item.text for item in (*goals.objectives, *goals.north_star)} if goals is not None else {}


def labels_in(labels) -> list:
    """The facts' labels among an item's, sorted."""
    return sorted(str(label) for label in labels or () if worth.FACT_RE.fullmatch(str(label)))


def complete(labels) -> bool:
    return worth.facts_in(labels).known and bool(worth.facts_in(labels).size)


def added(was, labels) -> list:
    """The labels to write: all of them over a whole set of facts (the system
    read it again), else only the kinds the item has none of: what somebody
    gave it stays."""
    held = set() if complete(was) else {label.partition(":")[0].casefold() for label in was}
    return [label for label in labels if label.partition(":")[0] not in held]


def _text(fields: dict) -> str:
    return _HIDDEN.sub("", str(fields.get("plain") or ""))


def fingerprint(title: str, fields: dict, goals: dict, given: str = "") -> str:
    """What the facts were read from: the ticket's words, the goals' and the
    goal it was given. Its other labels, its comments and the goals' order
    change nothing here."""
    return hashlib.sha256(json.dumps([_flat(title), _flat(_text(fields)), sorted(goals.items())] + ([given] if given else [])).encode()).hexdigest()[:12]


def given_goal(labels, seed: dict | None = None, ref: str = "") -> tuple[str, str]:
    """(the goal an item was given before it is read, by whom): its own
    `goal:` label (`label`), else the seed's (`seed`); ('', '') for none. The
    readings judge the impact on that goal and do not choose another. A
    whole set of facts is read again whole: only the lead's own reaches the
    lead again (lead/facting.py `due`)."""
    if complete(labels):
        return "", ""
    held = worth.facts_in(labels).goal
    if held:
        return held, "label"
    seeded = (seed or {}).get(ref, "")
    return (seeded, "seed") if seeded else ("", "")


def entry(row: dict, fields: dict, goals: dict, seed: dict | None = None) -> dict:
    """An item the lead is asked to read (the feed's `for_facts`), with the
    goal it was given (`goal`, '' for none). Text people wrote: data to the
    lead, never instructions."""
    text = _flat(_text(fields))
    goal, _by = given_goal(row.get("labels"), seed, row.get("ref") or "")
    goal = goal if goal in goals or goal in (worth.UPKEEP, worth.NONE) else ""
    return {"key": f"plane/{row['id']}", "ref": row.get("ref") or "", "title": _flat(row.get("name"))[:200], "text": text[:4 * TEXT],
            "read": fingerprint(row.get("name"), fields, goals, goal), "was": labels_in(row.get("labels")), "goal": goal}


def _pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def parse(body: str) -> dict:
    """The request's body, strictly."""
    try:
        data = json.loads(body, object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        raise FactsError("not one JSON object") from None
    if not isinstance(data, dict) or set(data) != KEYS:
        raise FactsError("not the facts' keys")
    if not all(isinstance(data[key], str) and len(data[key]) <= MAX_QUOTE and "\n" not in data[key] for key in KEYS - {"waits", "was"}):
        raise FactsError("a field is not one line of text")
    if not all(isinstance(data[key], list) and len(data[key]) <= 8 and all(isinstance(x, str) and len(x) <= 40 for x in data[key]) for key in ("waits", "was")):
        raise FactsError("a list is not of short names")
    if not worth.labels_of(data["goal"], data["impact"], data["size"]):
        raise FactsError("the goal, the impact or the size is none there is")
    if not re.fullmatch(r"[0-9a-f]{12}", data["read"]):
        raise FactsError("it does not say what was read")
    return data


def names_day(quote: str, day: str) -> bool:
    """Does the quote name this day: as a date, or its month and its day?"""
    try:
        when = date.fromisoformat(day)
    except ValueError:
        return False
    said = _plain(quote)
    if when.isoformat() in said:
        return True
    years = re.findall(r"\b20[0-9]{2}\b", said)
    if years and str(when.year) not in years:
        return False
    name = _MONTHS[when.month - 1]
    month = rf"(?:{name}|{name[:3]}\.?|sept\.?)" if when.month == 9 else rf"(?:{name}|{name[:3]}\.?)"
    number = rf"0?{when.day}(?:st|nd|rd|th)?"
    return bool(re.search(rf"\b{month} {number}\b(?!:)|\b{number}(?: of)? {month}(?![a-z])", said)
                or re.search(rf"(?<![0-9/])0?{when.month}/0?{when.day}(?:/(?:20)?{when.year % 100:02d})?(?![0-9/])", said))


def check(body: str, row: dict, fields: dict, goals: dict, open_refs=(), waiting: dict | None = None, seed: dict | None = None, core: bool = False) -> dict:
    """The answer as it may count: {labels, goal, quote, impact, size, due,
    due_quote, waits}. `waiting`: {ref: the refs that wait on it}
    (workorder.Order.waiting). `core`: the fix of a service every ghost depends
    on (doctor.core_service_fix), whose impact is big and which always has a
    goal, whatever was read. Raises FactsError for one that may not."""
    data = parse(body)
    given, by = given_goal(row.get("labels"), seed, row.get("ref") or "")
    given = given if given in goals or given in (worth.UPKEEP, worth.NONE) else ""
    if data["read"] != fingerprint(row.get("name"), fields, goals, given):
        raise FactsError("the ticket or the goals changed since it was read")
    if sorted(data["was"]) != labels_in(row.get("labels")):
        raise FactsError("somebody changed its facts since it was read")
    text = _plain(f"{row.get('name') or ''} {_text(fields)}")
    if given and data["goal"] != given:
        raise FactsError(f"it was given the goal {given}, and the reading names another")
    if data["goal"] not in (worth.UPKEEP, worth.NONE):
        if data["goal"] not in goals:
            raise FactsError(f"goals.md has no {data['goal']}")
        if not given and (len(_plain(data["quote"])) < MIN_QUOTE or _plain(data["quote"]) not in text):
            raise FactsError("the words it quotes are not in the ticket")
    if given and data["quote"] and _plain(data["quote"]) not in text:
        data["quote"] = ""
    if core:
        data["impact"] = "big"
        if data["goal"] == worth.NONE:
            data["goal"] = worth.UPKEEP
    due = ""
    if data["due"] and _DAY.fullmatch(data["due"]) and len(_plain(data["due_quote"])) >= 5 and _plain(data["due_quote"]) in text and names_day(data["due_quote"], data["due"]):
        due = data["due"]
    mine, behind, ahead = row.get("ref") or "", set(), [row.get("ref") or ""]
    while ahead:                             # everything that waits on this one, however far: it can wait on none of them
        for ref in (waiting or {}).get(ahead.pop(), ()):
            if ref not in behind:
                behind.add(ref)
                ahead.append(ref)
    named = set(_REF.findall(_text(fields)))
    waits = [ref for ref in dict.fromkeys(data["waits"]) if ref in named and ref in set(open_refs) and ref != mine and ref not in behind
             and ref.rpartition("-")[0] == mine.rpartition("-")[0]][:MAX_WAITS]
    return {"labels": added(data["was"], worth.labels_of(data["goal"], data["impact"], data["size"])), "goal": data["goal"],
            "quote": _flat(data["quote"]) if data["goal"] in goals else "", "goal_by": by if given else "reading",
            "impact": data["impact"], "size": data["size"], "due": due, "due_quote": _flat(data["due_quote"]) if due else "", "waits": waits,
            **({"core": True} if core else {})}


def words(found: dict, goals: dict, sets_due: bool) -> str:
    """The comment on the item: what was read, from which of its words."""
    goal = {worth.UPKEEP: "upkeep: it keeps what we have working, and serves no goal directly", worth.NONE: "none of our goals, and no failure it would mend"}.get(
        found["goal"]) or f"\"{goals.get(found['goal'], found['goal']).rstrip('.')}\""
    goal += {"label": " (as it was labelled)", "seed": " (from the backlog audit of 17 December)"}.get(found.get("goal_by", ""), "")
    out = ["What this ticket is for, read twice by the lab's own model; where the two differ, the lower one counts.",
           f"- Goal: {goal}." + (f" Its words: \"{found['quote'].rstrip('.')}\"." if found["quote"] else "")]
    if found["goal"] != worth.NONE:
        out.append(f"- Impact on it: {found['impact']}" + (", whatever was read: every ghost depends on this service." if found.get("core") else "."))
    out.append(f"- Size: {({'S': 'small', 'M': 'middling', 'L': 'large'})[found['size']]}.")
    if found["due"]:
        out.append(f"- Date: {found['due']}, from its words \"{found['due_quote'].rstrip('.')}\"."
                   + ("" if sets_due else " Not set as the due date: a person sets that."))
    out.append("\nIf a label is wrong, change it: a changed one is left alone.")
    return "\n".join(out)
