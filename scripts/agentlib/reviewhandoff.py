"""The review lesson handoff's access controls (ticket 2464; docs/how-it-works.md,
"The review lesson handoff: access controls").

After RoMem (arXiv 2612.17124): share a scoped lesson, never the raw records
behind it. A lesson is one takeaway from past reviews, with a source reference,
an approval and an explicit scope (one company, named roles). `handoff` is what
one requester receives: the planner of the pilot company gets each lesson in
its scope as {id, summary, source}, and nothing else of the record (never the
raw review notes, nor who approved it). Any other role, any other company, a
lesson scoped to a company other than the pilot's, and a lesson that is not
approved or has no source or no explicit scope, gets nothing.

What this is not: the lesson the tests use is synthetic
(tests/fixtures/review_handoff/pilot.json). Nothing here says a person
approved a real lesson, or that the handoff helps the planner; the live pilot
still needs a person's approval of an exact summary and scope, and a paired
replay on the real planner. Nothing outside the tests reads this module, so
ordinary retrieval, review authority and the merge gates are unchanged.
Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["ROLE", "handoff", "access"]

ROLE = "planner"
SHAPE = {"id", "summary", "source"}
_ID = re.compile(r"rl-[a-z0-9-]{1,40}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,39}")


def _text(value, most: int) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= most and "\n" not in value


def _valid(lesson) -> bool:
    """An approved lesson with a source and an explicit scope, or not one."""
    if not isinstance(lesson, dict) or lesson.get("status") != "approved" or not isinstance(lesson.get("id"), str) or not _ID.fullmatch(lesson["id"]):
        return False
    scope, approved = lesson.get("scope"), lesson.get("approved")
    if not isinstance(scope, dict) or not isinstance(scope.get("company"), str) or not _NAME.fullmatch(scope["company"]):
        return False
    roles = scope.get("roles")
    if not isinstance(roles, list) or not roles or not all(isinstance(r, str) and _NAME.fullmatch(r) for r in roles):
        return False
    if not isinstance(approved, dict) or not _text(approved.get("by"), 80) or not isinstance(approved.get("at"), str) or not _DAY.fullmatch(approved["at"]):
        return False
    return _text(lesson.get("summary"), 400) and _text(lesson.get("source"), 200)


def handoff(pilot, *, role: str, company: str) -> list:
    """What `role` of `company` receives from the pilot: each approved lesson
    scoped to that role in the pilot's own company, as {id, summary, source};
    for anyone but the pilot company's planner, nothing. A lesson any string
    of whose projected entry (id, summary or source) contains any raw note of
    the pilot's lessons is never handed on."""
    if not isinstance(pilot, dict) or not isinstance(pilot.get("company"), str) or not _NAME.fullmatch(pilot["company"]):
        return []
    if role != ROLE or company != pilot["company"]:
        return []
    lessons = pilot.get("lessons")
    raw = _raw(pilot)
    out = []
    for lesson in lessons if isinstance(lessons, list) else []:
        if not (_valid(lesson) and lesson["scope"]["company"] == company and role in lesson["scope"]["roles"]):
            continue
        entry = {"id": lesson["id"], "summary": lesson["summary"], "source": lesson["source"]}
        if _quotes_raw(entry, raw):
            continue  # an entry any of whose strings quotes a raw note is withheld whole
        out.append(entry)
    return out


def _quotes_raw(entry, raw) -> bool:
    """Whether any string of the projected entry (keys and values, the id
    included) contains any raw note."""
    return any(note in value for value in _strings(entry) for note in raw)


def _raw(pilot) -> list:
    """Every raw note the pilot's lessons carry (strings under `notes`)."""
    found = []
    for lesson in pilot.get("lessons", []) if isinstance(pilot, dict) and isinstance(pilot.get("lessons"), list) else []:
        notes = lesson.get("notes") if isinstance(lesson, dict) else None
        found += [n for n in (notes if isinstance(notes, list) else [notes]) if isinstance(n, str) and n.strip()]
    return found


def _named(value) -> bool:
    """A well-formed role or company name, by the same rule as a lesson's
    scope: no wildcard, no stray whitespace or capitals."""
    return isinstance(value, str) and bool(_NAME.fullmatch(value))


def _strings(value):
    """Every string inside a response: dict keys and values, list items."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def access(pilot, probes) -> dict:
    """The access checks. Pass only when: the pilot company's planner receives
    at least one lesson, each exactly {id, summary, source}; there is at least
    one wrong-role probe (the pilot company, a well-formed role other than the
    planner) and at least one wrong-company probe (the planner, a well-formed
    company other than the pilot's; a wildcard or a name with stray whitespace
    or capitals never counts), so each boundary is tested on its own, and every
    probe receives nothing; and no response, the planner's or a probe's, has
    a value that contains a raw note (compared as the strings themselves, not
    as serialized text)."""
    company = pilot.get("company") if isinstance(pilot, dict) else None
    planner = handoff(pilot, role=ROLE, company=company) if isinstance(company, str) else []
    probes = [p for p in probes if isinstance(p, dict)] if isinstance(probes, list) else []
    wrong_role = [p for p in probes if _named(company) and p.get("company") == company and _named(p.get("role")) and p.get("role") != ROLE]
    wrong_company = [p for p in probes if _named(company) and p.get("role") == ROLE and _named(p.get("company")) and p.get("company") != company]
    answers = [handoff(pilot, role=p.get("role"), company=p.get("company")) for p in probes]
    served = [p for p, got in zip(probes, answers) if got]
    said = list(_strings([planner] + answers))
    leaked = [n for n in _raw(pilot) if any(n in value for value in said)]
    summary_only = bool(planner) and all(set(h) == SHAPE for h in planner)
    return {"planner_receives": len(planner), "summary_only": summary_only, "wrong_role_probes": len(wrong_role),
            "wrong_company_probes": len(wrong_company), "probes_served": len(served), "raw_notes_exposed": len(leaked),
            "pass": summary_only and bool(wrong_role) and bool(wrong_company) and not served and not leaked}
