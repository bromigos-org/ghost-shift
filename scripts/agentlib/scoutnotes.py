"""Reviewed decision notes for rejected scout proposals, and their offline
replay (ticket 2354, narrowed by ticket 2775 and ticket 4250; docs/schedules.md,
"Decision notes for rejected scout proposals").

A decline that proposalfiling.py keeps stops the same idea said in the same
or similar words (schedroute.similar). It cannot stop another idea that is
turned down for the same reason, and it would stop an idea that comes back
in the form the reason asks for. A decision note says, for one real
rejection, why it was turned down, what shows it, which later proposals it
covers (by the part they change, or a path they name) and what makes one of
them worth another look.

  * `load(path)` / `check(data)`: the notes file (tests/fixtures/scout_notes/scout-decision-notes.json),
    strict: a note without a reason, evidence, a part or path it covers, or a
    reopen condition raises NoteError. A note that only says "no" would hide
    every later idea of its kind; one that says nothing of what reopens it
    cannot be held to it.
  * `covers(note, case)`: does the note speak to this proposal.
  * `reopens(note, case)`: does the proposal meet the note's reopen condition.
    Today the only condition is an experiment the experiments job itself
    accepts (experiments.parse), aimed at one of the note's targets: the
    same strict reader the job uses, so a block it would refuse never
    reopens anything here.
  * `replay(notes, cases)`: both runs over the same recorded proposals.
    "without note" is today's decline filter alone: the rejected proposal
    is declined through proposalfiling.decline and each case is matched
    against it the way proposalfiling.queue matches. "with note" is the
    same filter, then the notes. Each run counts repeats and valid
    reopenings (the cases' recorded `truth`), held and let through.

The live scout filing path (scripts/schedule.py) does not read the notes
yet; that is its own ticket. Reads no network, writes nothing. Standard
library only.
"""

from __future__ import annotations

import json

from . import experiments, proposalfiling

__all__ = ["VERSION", "TRUTHS", "NoteError", "load", "check", "covers", "reopens", "check_cases", "replay", "summary"]

VERSION = 1
TRUTHS = ("repeat", "reopening", "other")

_NOTE_KEYS = {"id", "rejected", "reason", "evidence", "covers", "reopen_when"}
_REJECTED_KEYS = {"title", "job", "proposed_in", "proposed_run", "key", "declined_by", "declined_in", "declined_run", "date"}
_CASE_KEYS = {"id", "title", "proposed_in", "date", "changes", "said", "experiment", "truth", "truth_from"}


class NoteError(Exception):
    """The notes or the replay cases are not in their documented shape."""


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _texts(value) -> bool:
    return isinstance(value, list) and all(_text(v) for v in value)


def _note(entry) -> dict:
    if not isinstance(entry, dict) or set(entry) != _NOTE_KEYS:
        raise NoteError(f"a note has exactly {sorted(_NOTE_KEYS)}: {str(entry)[:120]}")
    name = entry["id"]
    if not _text(name):
        raise NoteError(f"a note's id is a name, not {name!r}")
    rejected = entry["rejected"]
    if not isinstance(rejected, dict) or set(rejected) != _REJECTED_KEYS:
        raise NoteError(f"{name}: `rejected` has exactly {sorted(_REJECTED_KEYS)}")
    if not all(_text(rejected[k]) for k in ("title", "job", "proposed_in", "key", "declined_by", "declined_in", "date")):
        raise NoteError(f"{name}: `rejected` names the proposal, its run and who declined it where")
    if not all(isinstance(rejected[k], int) and rejected[k] > 0 for k in ("proposed_run", "declined_run")):
        raise NoteError(f"{name}: the runs that proposed and declined it are run numbers")
    if not _text(entry["reason"]):
        raise NoteError(f"{name}: a note needs the reason it was rejected")
    if not _texts(entry["evidence"]) or not entry["evidence"]:
        raise NoteError(f"{name}: a note needs the evidence for its reason")
    scope = entry["covers"]
    if not isinstance(scope, dict) or set(scope) != {"changes", "paths"} or not _texts(scope["changes"]) or not _texts(scope["paths"]):
        raise NoteError(f"{name}: `covers` has `changes` and `paths`, each a list of names")
    if not scope["changes"] and not scope["paths"]:
        raise NoteError(f"{name}: a note covers at least one part or path")
    reopen = entry["reopen_when"]
    if not isinstance(reopen, dict) or set(reopen) != {"experiment_targets", "text"} or not _text(reopen["text"]):
        raise NoteError(f"{name}: a note says what reopens it (`reopen_when` with `experiment_targets` and `text`)")
    targets = reopen["experiment_targets"]
    if not _texts(targets) or not targets or any(t not in experiments.SCORABLE for t in targets):
        raise NoteError(f"{name}: a reopen target is one the experiments job can score: {list(experiments.SCORABLE)}")
    return entry


def check(data) -> list[dict]:
    """The notes of a notes file's parsed JSON, or NoteError."""
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("notes"), list) or not data["notes"]:
        raise NoteError(f"not a decision notes file of version {VERSION} with at least one note")
    notes = [_note(entry) for entry in data["notes"]]
    ids = [n["id"] for n in notes]
    if len(ids) != len(set(ids)):
        raise NoteError("two notes share an id")
    return notes


def load(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as err:
        raise NoteError(f"{path}: cannot be read: {err}") from err
    return check(data)


def _experiment(case: dict) -> dict | None:
    """The case's experiment as the experiments job reads it from a ticket, or None."""
    block = case.get("experiment")
    if not isinstance(block, dict):
        return None
    return experiments.parse("## Experiment\n\n" + json.dumps(block, ensure_ascii=True))


def covers(note: dict, case: dict) -> bool:
    if case.get("changes") in note["covers"]["changes"]:
        return True
    block = case.get("experiment")
    return isinstance(block, dict) and block.get("target") in note["covers"]["paths"]


def reopens(note: dict, case: dict) -> bool:
    parsed = _experiment(case)
    return parsed is not None and parsed["target"] in note["reopen_when"]["experiment_targets"]


def check_cases(data) -> list[dict]:
    """The replay cases of a cases file's parsed JSON, or NoteError."""
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("cases"), list) or not data["cases"]:
        raise NoteError(f"not a replay cases file of version {VERSION} with at least one case")
    for case in data["cases"]:
        if not isinstance(case, dict) or not _CASE_KEYS <= set(case):
            raise NoteError(f"a case has at least {sorted(_CASE_KEYS)}: {str(case)[:120]}")
        if not _text(case["id"]):
            raise NoteError(f"a case's id is a name, not {case['id']!r}")
        if not _text(case["changes"]):
            raise NoteError(f"{case['id']}: a case names the part it changes as text, not {case['changes']!r}")
        if case["truth"] not in TRUTHS or not _text(case["truth_from"]) or not _text(case["title"]):
            raise NoteError(f"{case.get('id')}: a case has a title, a truth of {TRUTHS} and where that truth comes from")
    return data["cases"]


def _declined(notes: list[dict]) -> proposalfiling.State:
    """Today's decline memory holding each note's rejected proposal, made the
    way proposalfiling makes it: queued under its key, then declined."""
    state = proposalfiling.State()
    for note in notes:
        rejected = note["rejected"]
        state.queued.append({"key": rejected["key"], "ticket": {"title": rejected["title"]}})
        proposalfiling.decline(state, rejected["key"], note["reason"], rejected["date"])
    return state


def _run(state: proposalfiling.State, notes: list[dict], cases: list[dict]) -> dict:
    decisions = []
    for case in cases:
        before = proposalfiling._declined_as(state, case["title"])  # the match proposalfiling.queue makes
        if before is not None:
            decisions.append({"id": case["id"], "truth": case["truth"], "held": True, "by": f"declined {before['key']}"})
            continue
        held_by = next((n["id"] for n in notes if covers(n, case) and not reopens(n, case)), None)
        reopened = [n["id"] for n in notes if covers(n, case) and reopens(n, case)]
        entry = {"id": case["id"], "truth": case["truth"], "held": held_by is not None, "by": f"note {held_by}" if held_by else ""}
        if reopened and held_by is None:
            entry["reopens"] = reopened
        decisions.append(entry)
    counts = {}
    for truth in TRUTHS:
        mine = [d for d in decisions if d["truth"] == truth]
        counts[truth] = {"total": len(mine), "held": sum(d["held"] for d in mine), "let_through": sum(not d["held"] for d in mine)}
    return {"counts": counts, "cases": decisions}


def replay(notes: list[dict], cases: list[dict]) -> dict:
    """Both runs over the same cases: {"without note": ..., "with note": ...}."""
    return {"without note": _run(_declined(notes), [], cases), "with note": _run(_declined(notes), notes, cases)}


def summary(result: dict) -> list[str]:
    """One line a run: repeats and valid reopenings, held and let through."""
    lines = []
    for name, run in result.items():
        rep, reo, other = run["counts"]["repeat"], run["counts"]["reopening"], run["counts"]["other"]
        lines.append(f"{name}: repeats {rep['total']} (held {rep['held']}, let through {rep['let_through']}); "
                     f"valid reopenings {reo['total']} (let through {reo['let_through']}, held {reo['held']}); "
                     f"other {other['total']} (let through {other['let_through']}, held {other['held']})")
    return lines
