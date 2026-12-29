"""The weekly correction workflow after the attribution (ticket 2519,
control#4345; docs/schedules.md, "Corrections").

The weekly `corrections` job collects the week's signals by code
(agentlib/corrections.py) and a model judges each with one attribution
(`procedure_flaw`, `knowledge_gap`, `ambiguity`, `model_error`), proposing an
edit to the knowledge the ghosts read for a flaw or a gap. This module takes
the signals and that judgement and decides, by code, what comes out:

- **An edit** only for a `procedure_flaw` or a `knowledge_gap`, at most
  MAX_EDITS a week, and only when every step holds:
  1. *Minimal* (`edit_problem`): one knowledge file (docs, prompts,
     schedules), one place in it (the text it replaces is there exactly
     once), at most MAX_LINES lines changed. A decision record is changed one
     clause at a time, by its clause id, as `scripts/decision_records.py
     delta` makes it; never by rewriting the file. Never a closed or gated
     path, the reviewers' rules or the caps.
  2. *Reviewed by the other family, in a fresh context* (`review_packet`):
     the reviewer is a model of another family than the proposer's, by the
     gate's own rule (verdict.other_family: unknown is never another), and is
     shown only the signal, its case, the edit and the text it changes: not
     the proposer's reasoning. Only `approve` passes; any other answer is a
     refusal.
  3. *Replayed on the case that triggered it*: the replay is given the
     knowledge itself (`knowledge`: the whole file, or the clause, as it is
     today and with the edit applied), and the case must fail with today's
     and pass with the edit's. A case that cannot be replayed (no case, or
     the replay was unavailable) keeps no edit.
  4. *Retained*: the case is kept as a regression case with everything a
     rerun needs (the case, its finding, the whole edit and its
     fingerprint), in REGRESSION_FILE (`retain`, `save`). Each week first
     replays every kept case with the knowledge as it is then (`rerun`): a
     case passes once its edit is built (it is marked `landed`), and a later
     change that undoes the guidance shows as a regression.

`weekly` is the job's step after the model: it reads the `_corrections.json`
the corrections job's prepare step wrote and writes OUT_FILE beside it.
- **One question, and no edit,** for each `ambiguity` (the people who know
  disagree): to the founders when its topic is on the founders' list
  (FOUNDERS_LIST), else to VECTOR. An edit the model attached to it is
  dropped.
- **Nothing** for a `model_error`.

Every refusal is kept in `dropped` with its reason, so the digest can say
why. The reviewer and the replay are ports the caller passes in (the job
asks real models; the tests pass fixtures that answer as those do).

Standard library only.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import posixpath

from . import controlpaths, verdict

__all__ = ["run", "weekly", "rerun", "load", "save", "knowledge", "occurrences", "clause_texts", "reader", "edit_problem", "review_packet", "case_of", "fingerprint", "retain", "question_for", "EDIT_KINDS", "FOUNDERS_LIST",
           "MAX_EDITS", "MAX_LINES", "MAX_TEXT", "KNOWLEDGE", "REFUSED"]

EDIT_KINDS = ("procedure_flaw", "knowledge_gap")
# The founders' list (schedules/corrections.md): only these reach a founder; any other disagreement is VECTOR's.
FOUNDERS_LIST = ("money", "secrets", "sign_ins", "legal_terms", "customers_data", "sent_outward", "canon")
MAX_EDITS = 3                 # edits proposed in one week (schedules/corrections.md: "at most three")
MAX_LINES = 8                 # lines an edit may change, removed and added together
MAX_TEXT = 1200               # characters of the text an edit replaces, and of its new text
# The knowledge the ghosts read, and nothing else: Markdown under these folders.
KNOWLEDGE = ("docs/", "prompts/", "schedules/")
DECISIONS = "docs/decisions/"
# The reviewers' rules and the caps: never a correction's edit (CORRECTIONS_NOTE, scripts/schedule.py).
REFUSED = ("prompts/review", "review-rules.yml", "policy.yml")
VERDICTS = ("approve", "request_changes")
# The kept regression cases, under the repository root (`load`, `save`, `weekly`).
REGRESSION_FILE = "data/correction-cases.json"
# What the job step writes beside `_corrections.json` in the job's data folder.
OUT_FILE = "_correction_flow.json"


def occurrences(text: str, find: str) -> int:
    """How often `find` is in `text`, overlapping matches counted ('aa' is
    twice in 'aaa')."""
    count, at = 0, text.find(find)
    while find and at != -1:
        count += 1
        at = text.find(find, at + 1)
    return count


def _lines(text: str) -> list[str]:
    return str(text).splitlines()


def changed_lines(before: str, after: str) -> int:
    """Lines removed plus lines added between two texts."""
    return sum(1 for line in difflib.ndiff(_lines(before), _lines(after)) if line[:2] in ("- ", "+ "))


def edit_problem(edit, read, clauses: dict | None = None) -> str:
    """Why an edit is not a minimal edit to the knowledge, or '' when it is.
    `edit` is {"path", "find", "replace"} for a document, prompt or brief, or
    {"clause", "text"} for one clause of a decision record in force.
    `read(path)` gives a file's text today (None when there is none);
    `clauses` is {clause id: its text today}."""
    if not isinstance(edit, dict):
        return "no edit"
    if "clause" in edit:
        if set(edit) != {"clause", "text"}:
            return "a clause edit names the clause and its new words, nothing else"
        before = (clauses or {}).get(str(edit["clause"]))
        if before is None:
            return f"clause {edit['clause']} is not a clause of a decision record in force"
        after = edit["text"]
        if not isinstance(after, str) or not after.strip() or len(after) > MAX_TEXT:
            return f"a clause's new words are 1 to {MAX_TEXT} characters"
        if after.strip() == before.strip():
            return "the edit changes nothing"
        if changed_lines(before, after) > MAX_LINES:
            return f"the edit changes more than {MAX_LINES} lines"
        return ""
    if set(edit) != {"path", "find", "replace"}:
        return "an edit names one file, the text it replaces and the new text, nothing else"
    path, find, replace = edit["path"], edit["find"], edit["replace"]
    if not all(isinstance(v, str) for v in (path, find, replace)):
        return "an edit's path, text and new text are text"
    if "\\" in path or path != posixpath.normpath(path):
        return f"{path} is not written plainly (no ./, .., // or backslash)"
    if path.startswith("/") or ".." in path.split("/") or not path.endswith(".md") or not path.startswith(KNOWLEDGE):
        return f"{path} is not a knowledge file (Markdown under {', '.join(KNOWLEDGE)})"
    if path.startswith(DECISIONS):
        return "a decision record is changed one clause at a time, by its clause id (scripts/decision_records.py delta)"
    if path.startswith(REFUSED) or controlpaths.control_closed(path) or controlpaths.control_gated(path):
        return f"{path} is the engine's guards, the reviewers' rules or the caps: never a correction's edit"
    if not find.strip() or len(find) > MAX_TEXT or len(replace) > MAX_TEXT:
        return f"the text replaced is 1 to {MAX_TEXT} characters, and so is the new text"
    today = read(path)
    if today is None:
        return f"{path} does not exist"
    found = occurrences(today, find)
    if found != 1:
        return f"the text to replace is in {path} {found} times, not once"
    if replace == find:
        return "the edit changes nothing"
    if changed_lines(find, replace) > MAX_LINES:
        return f"the edit changes more than {MAX_LINES} lines"
    return ""


def fingerprint(edit: dict) -> str:
    """A short, stable id for one edit's exact words."""
    return hashlib.sha256(json.dumps(edit, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def case_of(signal: dict) -> dict | None:
    """The case a signal's edit is replayed on: the ticket and commit a
    reviewer asked changes on, or the merged change that was reverted. A
    repeated finding is replayed on the newest of its tickets' requests,
    which the caller passes as its own signal; on its own it has none."""
    kind = signal.get("kind")
    if kind == "request_changes" and signal.get("repo") and signal.get("issue") and signal.get("sha"):
        return {"repo": signal["repo"], "issue": signal["issue"], "sha": signal["sha"]}
    if kind == "revert" and signal.get("repo") and signal.get("pr"):
        return {"repo": signal["repo"], "pr": signal["pr"]}
    return None


def review_packet(signal: dict, edit: dict, before: str) -> dict:
    """What the reviewer of the other family is shown, built afresh: the
    signal's own words and case, the edit, and the text it changes today.
    Never the proposer's reasoning or the rest of the week."""
    return {"signal": {k: signal[k] for k in ("id", "kind", "finding", "title", "more") if k in signal},
            "case": case_of(signal), "edit": dict(edit), "before": before}


def question_for(signal: dict, judged: dict) -> tuple[dict | None, str]:
    """(the one question for an ambiguity, why there is none)."""
    asked = judged.get("disagreement")
    if not isinstance(asked, dict):
        return None, "an ambiguity names what the people who know disagree on"
    question, options, topic = asked.get("question"), asked.get("options"), asked.get("topic")
    if not isinstance(question, str) or not question.strip() or len(question) > MAX_TEXT:
        return None, "an ambiguity's question is 1 to 1200 characters"
    if not isinstance(options, list) or not 2 <= len(options) <= 4 or not all(isinstance(o, str) and o.strip() for o in options):
        return None, "an ambiguity gives two to four readings"
    return {"to": "founders" if topic in FOUNDERS_LIST else "vector", "signal": signal["id"], "question": question.strip(),
            "options": [o.strip() for o in options], "topic": topic if isinstance(topic, str) else ""}, ""


def reader(root: str):
    """`read(path)` for `run`: a file's text under `root`, or None when it
    is not a plain file there. A path through a symbolic link is None, so a
    link cannot make a refused file look like a knowledge file."""
    base = os.path.realpath(root)

    def read(path: str):
        plain = os.path.normpath(os.path.join(base, path))
        if os.path.realpath(plain) != plain or not plain.startswith(base + os.sep) or not os.path.isfile(plain):
            return None
        with open(plain, encoding="utf-8") as handle:
            return handle.read()
    return read


def clause_texts(records: list) -> dict:
    """{clause id: its text} of the decision records in force
    (agentlib/decisions.py)."""
    from . import decisions
    return {c["id"]: c["text"] for r in decisions.in_force(records) for c in decisions.clauses(r)}


def knowledge(edit: dict, read, clauses: dict | None, applied: bool) -> dict | None:
    """The knowledge a replay is run with: {"path", "text"} (the whole file)
    or {"clause", "text"}, today's or with the edit applied; None when today's
    is gone."""
    if "clause" in edit:
        today = (clauses or {}).get(edit["clause"])
        return None if today is None else {"clause": edit["clause"], "text": edit["text"] if applied else today}
    today = read(edit["path"])
    if today is None:
        return None
    return {"path": edit["path"], "text": today.replace(edit["find"], edit["replace"], 1) if applied else today}


def rerun(kept: list, replay, read, clauses: dict | None = None, today: str = "") -> dict:
    """Every kept regression case replayed with the knowledge as it is now
    (the file or clause its edit changed, read again). Returns {passed,
    regressed, pending, unavailable} (signal ids) and `cases`: the kept set
    with `landed` set on a case the first time it passes. A failing case is
    `regressed` once it has landed (passed before) and `pending` until then
    (its edit is a proposal not built yet). A case whose knowledge is gone,
    or that cannot be replayed, is unavailable, never passed."""
    out = {"passed": [], "regressed": [], "pending": [], "unavailable": [], "cases": []}
    for case in kept:
        case = dict(case) if isinstance(case, dict) else {"signal": str(case)}
        edit = case.get("edit")
        now = knowledge(edit, read, clauses, applied=False) if isinstance(edit, dict) and isinstance(case.get("case"), dict) else None
        said = replay(case["case"], now) if now is not None else "unavailable"
        if said == "pass":
            out["passed"].append(case["signal"])
            case.setdefault("landed", today)
        elif said == "fail":
            out["regressed" if case.get("landed") is not None else "pending"].append(case["signal"])
        else:
            out["unavailable"].append(case["signal"])
        out["cases"].append(case)
    return out


def load(path: str) -> list:
    """The kept regression cases in `path`; [] when there is no file yet. A
    file that is there and unreadable raises: the set is never quietly reset."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError(f"{path} is not a regression set ({{\"cases\": [...]}})")
    return data["cases"]


def save(path: str, cases: list) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"about": "The corrections workflow's regression cases (agentlib/correctionflow.py): each a case a kept knowledge edit "
                            "made pass; `rerun` replays them with the knowledge as it is now.", "cases": cases}, handle, indent=1, ensure_ascii=False)
        handle.write("\n")


def weekly(data_dir: str, judged: dict, proposer: str, reviewers: list, review, replay, root: str, today: str = "",
           families: dict | None = None) -> dict:
    """The corrections job's step after the model: reads the `_corrections.json`
    its prepare step wrote in `data_dir` (scripts/schedule.py, the
    `corrections` kind), the knowledge and decision records under `root`, and
    the kept regression set (REGRESSION_FILE under `root`); replays every
    kept case first, then runs this week's (`run`); writes the outcome to
    OUT_FILE in `data_dir` and the regression set back. Returns the outcome,
    with `regressions`: the kept cases' rerun."""
    from . import corrections, decisions
    with open(os.path.join(data_dir, corrections.FILE), encoding="utf-8") as handle:
        collected = json.load(handle)
    read = reader(root)
    clauses = clause_texts(decisions.read_folder(os.path.join(root, decisions.FOLDER)))
    kept_path = os.path.join(root, REGRESSION_FILE)
    before = rerun(load(kept_path), replay, read, clauses, today=today)
    out = run(collected, judged, proposer, reviewers, review, replay, read, clauses=clauses, families=families, kept=before.pop("cases"), today=today)
    out["regressions"] = before
    save(kept_path, out["regression"])
    with open(os.path.join(data_dir, OUT_FILE), "w", encoding="utf-8") as handle:
        json.dump(out, handle, indent=1, ensure_ascii=False)
    return out


def retain(kept: list, cases: list) -> list:
    """The regression cases with this week's added: one per signal and edit
    fingerprint, the earlier first."""
    seen = {(c.get("signal"), c.get("fingerprint")) for c in kept}
    out = list(kept)
    for case in cases:
        if (case["signal"], case["fingerprint"]) not in seen:
            seen.add((case["signal"], case["fingerprint"]))
            out.append(case)
    return out


def run(collected: dict, judged: dict, proposer: str, reviewers: list, review, replay, read, clauses: dict | None = None,
        families: dict | None = None, kept: list | None = None, today: str = "") -> dict:
    """One week of the workflow. `collected` is `_corrections.json`
    (corrections.collect); `judged` is the model's answer, {signal id:
    {"attribution", "why", "edit"?, "disagreement"?}}; `proposer` the model
    that judged it; `reviewers` the models that may review, best first.
    `review(model, packet)` answers {"verdict", "why"}; `replay(case,
    knowledge)` answers "pass", "fail" or "unavailable" for the case
    replayed with that knowledge (`knowledge`). `kept` is the
    regression set so far. Returns {edits, questions, regression, dropped,
    unjudged}."""
    signals = {s["id"]: s for s in collected.get("signals") or []}
    writer = verdict.model_family(proposer, families)
    edits, questions, new_cases, dropped = [], [], [], []
    judged = judged if isinstance(judged, dict) else {}

    def drop(sid, why):
        dropped.append({"signal": sid, "why": why})

    for sid in [s for s in signals if s in judged] + sorted(s for s in judged if s not in signals):
        if sid not in signals:
            drop(sid, "not a signal of this week")
            continue
        signal, answer = signals[sid], judged[sid]
        attribution = answer.get("attribution") if isinstance(answer, dict) else None
        if attribution == "model_error":
            continue
        if attribution == "ambiguity":
            question, why = question_for(signal, answer)
            if question is None:
                drop(sid, why)
            else:
                questions.append(question)
            if answer.get("edit") is not None:
                drop(sid, "an ambiguity gets a question, never an edit")
            continue
        if attribution not in EDIT_KINDS:
            drop(sid, f"unknown attribution {attribution!r}")
            continue
        edit = answer.get("edit")
        if edit is None:
            continue  # a flaw or a gap the model proposes nothing for: nothing to check
        if len(edits) >= MAX_EDITS:
            drop(sid, f"over the week's {MAX_EDITS} edits")
            continue
        problem = edit_problem(edit, read, clauses)
        if problem:
            drop(sid, problem)
            continue
        case = case_of(signal)
        if case is None:
            drop(sid, "no case to replay")
            continue
        model = next((m for m in reviewers if writer != "unknown" and verdict.other_family(m, writer, families)), None)
        if model is None:
            drop(sid, f"no reviewer of another family than the proposer's ({writer})")
            continue
        before = (clauses or {})[edit["clause"]] if "clause" in edit else edit["find"]
        answer_ = review(model, review_packet(signal, edit, before))
        said = answer_.get("verdict") if isinstance(answer_, dict) else None
        if said not in VERDICTS:
            drop(sid, f"the review by {model} gave no verdict")
            continue
        if said != "approve":
            drop(sid, f"the review by {model} asked for changes: {str(answer_.get('why') or '')[:300]}")
            continue
        without, with_ = replay(case, knowledge(edit, read, clauses, False)), replay(case, knowledge(edit, read, clauses, True))
        if "unavailable" in (without, with_) or without not in ("pass", "fail") or with_ not in ("pass", "fail"):
            drop(sid, "the case could not be replayed")
            continue
        if without == "pass":
            drop(sid, "the case passes without the edit: the replay does not show the edit is needed")
            continue
        if with_ != "pass":
            drop(sid, "the case still fails with the edit")
            continue
        print_ = fingerprint(edit)
        new_cases.append({"signal": sid, "case": case, "finding": signal.get("finding") or signal.get("title") or "", "edit": dict(edit),
                          "fingerprint": print_, "expect": "pass", "kept": today})
        edits.append({"signal": sid, "attribution": attribution, "edit": dict(edit), "fingerprint": print_,
                      "review": {"model": model, "family": verdict.model_family(model, families)},
                      "replay": {"without": without, "with": with_}})
    return {"edits": edits, "questions": questions, "regression": retain(list(kept or []), new_cases), "dropped": dropped,
            "unjudged": [s for s in signals if s not in judged]}
