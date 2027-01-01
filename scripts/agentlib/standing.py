"""The standing decisions register (docs/lead.md, "Standing decisions").

The owner, 2026-12-15, after 49 questions waited in Needs you and about 25 of
them were already settled by his standing decisions or were repeats: the
system answers these itself next time.

`standing-decisions.yml` in the control repository holds the company's
standing decisions, one entry each: the rule, the questions it settles
(`settles`: the Needs-you cards, `Q-<n>`, and the tracker items,
`<PROJECT>-<n>`), the words a new question on the same matter carries
(`match`), the date, where it was decided (`source`), and the answer it gives
(`answer`: go, note, later or decline, with the choice's `label` and
`effect`). The tick reads it (agentlib/feed.py `standing`, mirror only) and the
lead answers from it before it would ask a founder (lead/asking.py,
lead/answering.py):

  * a question it settles that is not the founders' alone is answered by
    VECTOR with the rule cited, and no card is filed;
  * one it settles that is reserved (money, arming, funds, legal terms, a
    secret, a sign-in, a send in a person's name) still goes to the owner,
    "Settled by SD-n: ... Confirm", with the rule's answer as the
    recommended choice, so one tap (or the CLI's `ghosts answer
    --recommended`) confirms it.

An entry with `confirm: true` is the second kind whoever the item is for: it
only ever recommends, and the owner answers (a price, a decision that
replaced an older one).

Code decides what a rule settles, never a model: an item whose tracker
reference a rule lists, or whose title carries every part of one of its
`match` phrases (parts joined by " + ", each from the start of a word, case
aside). Two rules
that would answer the same question differently settle nothing (the newest
date first otherwise).

The newest word wins (2026-12-26: Q-413 and Q-442 recommended SD-17's answer
of 15 December on an item decided otherwise on the 18th). An item that says of
itself that it was decided on a later day (`decided_on`) is not settled by an
older entry or answer. An item's text is anyone's, so that day only takes the
older answer away; it never gives one.

Standard library only, and nothing else of agentlib: the lead's image
carries this file beside founderq.py.
"""

from __future__ import annotations

import re

__all__ = ["FILE", "ANSWERS", "check", "entries_of", "settles", "decided_on", "settled_ref", "basis_line"]

FILE = "standing-decisions.yml"
ANSWERS = ("go", "note", "later", "decline")
MAX_ENTRIES = 200
MAX_SETTLES = 20
MAX_MATCH = 12
ID_RE = re.compile(r"SD-[1-9][0-9]{0,3}")
REF_RE = re.compile(r"(?:Q-[1-9][0-9]{0,8}|[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8})")
DATE_RE = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
_PHRASE_RE = re.compile(r"[a-z0-9][a-z0-9 .'/-]{1,59}")
_TEXT = {"rule": (8, 300), "source": (3, 200), "label": (2, 60), "effect": (4, 160)}
_KEYS = {"rule", "date", "source", "settles", "match", "answer", "label", "effect", "confirm"}
_REQUIRED = {"rule", "date", "source", "answer", "label", "effect"}


def _clean(value) -> str:
    return " ".join(str(value).split())


def check(data) -> tuple[list[dict], list[str]]:
    """(the entries, each held to its shape, newest date first; the problems,
    one line each). `data`: the file as parsed ({schema, decisions: {id:
    {...}}}). An entry with a problem is left out, never half used."""
    errors: list[str] = []
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("decisions"), dict):
        return [], ["the register needs `schema: 1` and a `decisions:` mapping"]
    out, owners = [], {}
    for rid, spec in list(data["decisions"].items())[:MAX_ENTRIES]:
        where = f"decision {rid}"
        if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
            errors.append(f"{where}: an id is SD-<n>")
            continue
        if not isinstance(spec, dict) or set(spec) - _KEYS or _REQUIRED - set(spec):
            errors.append(f"{where}: needs {', '.join(sorted(_REQUIRED))}, and may have settles, match and confirm (nothing else)")
            continue
        bad = [key for key, (low, high) in _TEXT.items() if not isinstance(spec.get(key), str) or not low <= len(_clean(spec[key])) <= high]
        if bad:
            errors.append(f"{where}: {', '.join(bad)} too short, too long or not text")
            continue
        if not isinstance(spec.get("date"), str) or not DATE_RE.fullmatch(spec["date"]):
            errors.append(f"{where}: date is YYYY-MM-DD")
            continue
        if spec.get("answer") not in ANSWERS:
            errors.append(f"{where}: answer is one of {', '.join(ANSWERS)}")
            continue
        if spec.get("confirm", True) is not True:
            errors.append(f"{where}: confirm is true or left out")
            continue
        settled = spec.get("settles", [])
        if not isinstance(settled, list) or len(settled) > MAX_SETTLES or not all(isinstance(r, str) and REF_RE.fullmatch(r) for r in settled):
            errors.append(f"{where}: settles is a list of at most {MAX_SETTLES} Q-<n> or PROJECT-<n> references")
            continue
        phrases = spec.get("match", [])
        if (not isinstance(phrases, list) or len(phrases) > MAX_MATCH
                or not all(isinstance(p, str) and all(_PHRASE_RE.fullmatch(part.strip()) for part in p.casefold().split(" + ")) for p in phrases)):
            errors.append(f"{where}: match is a list of at most {MAX_MATCH} lower-case phrases, parts joined by ' + '")
            continue
        clash = [ref for ref in settled if ref in owners]
        if clash:
            errors.append(f"{where}: {', '.join(clash)} already settled by {owners[clash[0]]}")
            continue
        for ref in settled:
            owners[ref] = rid
        out.append({"id": rid, "rule": _clean(spec["rule"]), "date": spec["date"], "source": _clean(spec["source"]),
                    "settles": list(dict.fromkeys(settled)), "match": [_clean(p.casefold()) for p in phrases],
                    "answer": spec["answer"], "label": _clean(spec["label"]), "effect": _clean(spec["effect"]),
                    **({"confirm": True} if spec.get("confirm") else {})})
    out.sort(key=lambda e: e["date"], reverse=True)
    return out, errors


def entries_of(raw) -> list[dict]:
    """The register as the feed carries it (`standing`), each entry checked
    again: a list of entries, or [] for anything else."""
    if not isinstance(raw, list):
        return []
    entries, _ = check({"schema": 1, "decisions": {e.get("id"): {k: v for k, v in e.items() if k != "id"}
                                                   for e in raw[:MAX_ENTRIES] if isinstance(e, dict) and isinstance(e.get("id"), str)}})
    return entries


def _has(text: str, part: str) -> bool:
    # From the start of a word, so a part may be a stem: "licen" is licence and license, "purchase" purchases.
    return re.search(r"(?<![a-z0-9])" + re.escape(part), text) is not None


def settles(entries, refs=(), words=()) -> dict | None:
    """The entry that settles a question, or None: one that lists one of
    `refs` (its Q-<n>, its tracker item), else one with a `match` phrase
    whose every part is in `words` (the item's title, the question's own
    words). When rules that would answer differently both settle it: None,
    never a guess."""
    wanted = {r for r in refs if isinstance(r, str)}
    found = [e for e in entries if wanted & set(e["settles"])]
    if not found:
        text = " " + " ".join(_clean(w).casefold() for w in words if isinstance(w, str)) + " "
        found = [e for e in entries if any(all(_has(text, part.strip()) for part in phrase.split(" + ")) for phrase in e["match"])]
    if not found:
        return None
    if len({(e["answer"], e["label"]) for e in found}) > 1:
        return None
    return found[0]


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAY = (r"(?:(?P<iso>20[0-9]{2}-[0-9]{2}-[0-9]{2})|(?P<day>[0-9]{1,2})\s+(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
        r"(?:\s+(?P<year>20[0-9]{2}))?)")
_DECIDED_TITLE = re.compile(r"(?i)\(decided\s+(?:on\s+)?" + _DAY + r"\)")
_DECIDED_TEXT = re.compile(r"(?i)\A\W*decided\b[^\n]{0,60}?\b" + _DAY + r"\b")


def decided_on(title, text, today: str) -> str:
    """The day an item says it was decided on, YYYY-MM-DD, or "": its title
    ends "(decided 18 Dec)" or its text opens "Decided. The owner, 18 December
    2026". A day without a year is the last one before `today`; a day after
    `today` is none. The later of the two when both say one."""
    days = []
    for pattern, words in ((_DECIDED_TITLE, title), (_DECIDED_TEXT, text)):
        found = pattern.search(words) if isinstance(words, str) else None
        if found is None:
            continue
        if found["iso"]:
            day = found["iso"]
        else:
            rest = f"{_MONTHS.index(found['month'].casefold()) + 1:02d}-{int(found['day']):02d}"
            day = f"{found['year'] or today[:4]}-{rest}"
            if not found["year"] and day > today:
                day = f"{int(today[:4]) - 1}-{rest}"
        if DATE_RE.fullmatch(day) and day <= today:
            days.append(day)
    return max(days, default="")


def settled_ref(entry: dict) -> str:
    """How a card or a comment cites it: `SD-4 (2026-12-15, Q-146 ...)`."""
    return f"{entry['id']} ({entry['date']}, {entry['source']})"


def basis_line(entry: dict, most: int = 300) -> str:
    """One line: the rule and where it came from."""
    line = f"Settled by standing decision {entry['id']}: {entry['rule']} ({entry['date']}; {entry['source']})."
    return line if len(line) <= most else line[:most - 1].rstrip() + "…"
