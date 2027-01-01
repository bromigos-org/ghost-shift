"""The review verdict parser. It fails closed.

The reviewer model read a diff an agent wrote, and the diff may try to talk it
into approving, so its answer is untrusted. Anything other than exactly one
well-formed verdict is "unavailable", never an approval, and a merge needs
BOTH `approve` and risk `low`.

Coverage. The answer also says which changed files the reviewer read
(`reviewed_paths`), which it did not (`omitted_paths`), whether its review
is `complete`, and what it could not judge (`limitations`). The engine, not
the model, decides whether an approval counts: only when `complete` is true,
nothing is omitted, and `reviewed_paths` is exactly the system's own list of
the files the diff changes (as the prompt's CHANGED FILES block shows them).
A file missing from it, one the diff does not change, or the same name
twice, and the approval is "unavailable" (error `coverage`): never an
approval, never a rejection the author would be asked to fix. The check
idea is Paperclip's (`githubCompleteCoverageGap`, MIT; THIRD_PARTY_NOTICES.md).

tests/test_verdict.py carries the cases, including the three ways an earlier
version of this parser could be made to accept a verdict planted in a diff.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from . import approvals, controlpaths, ghosttickets, markers, prompts, spentplans

__all__ = ["parse_verdict", "sanitize_for_comment", "evaluate", "render_pr_comment", "render_ledger_comment", "paths_digest", "UNAVAILABLE"]

UNAVAILABLE = "reviewer unavailable"
VERDICTS = ("approve", "request_changes")
RISKS = ("low", "medium", "high")
MAX_INPUT = 256 * 1024  # an answer lists every changed file: room for max_push_files names
MAX_REASONS = 15
MAX_REASON_CHARS = 500
MAX_PATHS = 5000
MAX_PATH_CHARS = 1024
MAX_LIMITATIONS = 15

_CONTROL = re.compile("[\u0000-\u0008\u000b-\u001f\u007f​-‏ -‮⁠-⁤﻿]")


def _clean(text: str) -> str:
    return _CONTROL.sub("", text).strip()


def _texts(value, most: int) -> list[str] | None:
    """A list of strings, cleaned and capped, or None if it is not one."""
    if not isinstance(value, list) or not all(isinstance(r, str) for r in value):
        return None
    cleaned = [r for r in (_clean(r) for r in value) if r][:most]
    return [r if len(r) <= MAX_REASON_CHARS else r[: MAX_REASON_CHARS - 1] + "…" for r in cleaned]


def _paths(value) -> list[str] | None:
    """File names exactly as the reviewer wrote them, or None. Nothing is
    normalised (`./a.py` is not `a.py`, `A.py` is not `a.py`): the engine
    compares them with its own list as they are."""
    if not isinstance(value, list) or len(value) > MAX_PATHS:
        return None
    if not all(isinstance(p, str) and 0 < len(p) <= MAX_PATH_CHARS for p in value):
        return None
    return list(value)


def _as_verdict(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    verdict = value.get("verdict")
    risk = value.get("risk")
    verdict = verdict.strip().lower() if isinstance(verdict, str) else None
    risk = risk.strip().lower() if isinstance(risk, str) else None
    if verdict not in VERDICTS or risk not in RISKS:
        return None
    reasons = _texts(value.get("reasons"), MAX_REASONS)
    limitations = _texts(value.get("limitations"), MAX_LIMITATIONS)
    reviewed, omitted = _paths(value.get("reviewed_paths")), _paths(value.get("omitted_paths"))
    # Exactly a JSON boolean: not 1, not "true".
    complete = value.get("complete")
    if isinstance(value.get("reasons"), list) and reasons is not None and len(reasons) != min(len(value["reasons"]), MAX_REASONS):
        # A blank reason was dropped: the numbers in `findings` would point
        # at the wrong reasons, so no reason is scored.
        value = {k: v for k, v in value.items() if k != "findings"}
    if reasons is None or limitations is None or reviewed is None or omitted is None or not isinstance(complete, bool):
        return None
    found = {"verdict": verdict, "risk": risk, "reasons": reasons, "reviewed_paths": reviewed, "omitted_paths": omitted, "complete": complete,
             "limitations": limitations}
    if "findings" in value:
        scores = _findings(value["findings"], reasons)
        if scores is None:
            return None
        found["reasons"] = with_scores(reasons, scores)
        found["scored"] = len(scores)
    else:
        found["reasons"] = with_scores(reasons, {})
    # Classes for the round rule, by reason number; none when a blank reason
    # was dropped (the numbers would point at the wrong reasons).
    if "classes" in value:
        classed = isinstance(value.get("reasons"), list) and len(reasons) == min(len(value["reasons"]), MAX_REASONS)
        found["classes"] = _classes(value["classes"], reasons) if classed else {}
    return found


_THINK = re.compile(r"</?\s*think", re.I)
_FENCE = re.compile(r"\A```(?:json)?[ \t]*\n(.*)\n```\Z", re.S)
_KEYS = {"verdict", "reasons", "risk", "reviewed_paths", "omitted_paths", "complete", "limitations"}
# Keys an answer may add, each at most once: the proposed tickets the
# reviewer strikes (by their number in the PROPOSED TICKETS block), and its
# own findings that are out of scope for the change under review, which the
# system files as tickets. They decide nothing about the change
# (agentlib/ghosttickets.py).
_OPTIONAL = {"strike_tickets", "out_of_scope", "contradicts", "findings", "classes", "addressed"}
# The optional keys, for the gate's answer schema (scripts/review.py GATE_SCHEMA).
OPTIONAL_KEYS = frozenset(_OPTIONAL)
MAX_STRIKE = 3
# "addressed": the ids of the passages the system found addressed to the
# reviewer (agentlib/addressed.py), each named by the answer; an approval
# counts only when it names every one (`evaluate`'s `addressed`).
_ADDRESSED_ID = re.compile(r"\AR[1-9]\Z")
MAX_ADDRESSED = 9
# "Contradicts decision <id>" (prompts/review-decisions.md): the decision
# records in force that the change goes against, each {"decision": id,
# "why": one sentence}. Only with a request for changes, and only an id the
# reviewer was shown in full (`evaluate`'s `decisions`); the work run sends
# such a change to a person instead of a fix round (scripts/work.py).
MAX_CONTRADICTS = 3
_DECISION_ID = re.compile(r"^[0-9]{8}-[0-9]{6}$")


def _contradicts(value) -> list[dict] | None:
    """[{decision, why}] from the answer, or None if it is not a list of
    such objects (the answer is then refused, like any wrong shape)."""
    if not isinstance(value, list) or len(value) > MAX_CONTRADICTS:
        return None
    out = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"decision", "why"} or not isinstance(item["decision"], str) or not isinstance(item["why"], str):
            return None
        if not _DECISION_ID.match(item["decision"]) or not _clean(item["why"]):
            return None
        if item["decision"] not in [o["decision"] for o in out]:
            out.append({"decision": item["decision"], "why": _clean(item["why"])[:MAX_REASON_CHARS]})
    return out


# How often a finding would bite and how bad it would be, each 1 to 10, per
# reason (the key `findings`: [{"reason": n, "how_often": 1-10, "how_bad":
# 1-10}], n counting the reasons from 1). For ordering and display only:
# nothing that decides a verdict, a merge or a round reads them
# (tests/test_verdict.py `ScoresDecideNothingTest`).
SCORE_KEYS = {"reason", "how_often", "how_bad"}
_SCORE_SUFFIX = re.compile(r"\s*\(how often ([1-9]|10)/10, how bad ([1-9]|10)/10\)\s*$")


# The round rule (docs/how-it-works.md, "The round rule"). From fix round 2
# the reviewer classes each open point (the key `classes`: [{"reason": n,
# "class": "minor"} or {"reason": n, "class": "serious", "category": one of
# SERIOUS, "why": one line}]), and a request for changes blocks only on a
# `[prior]` point still open, a `[regression]`, or a `[new]` one classed
# serious. Anything else (an untagged point, an unclassed open point, a
# class of another shape) leaves the verdict as the reviewer gave it.
CLASSES = ("serious", "minor")
SERIOUS = ("security", "data_loss", "broken_build", "done_when_not_met", "test_faked", "guard_bypassed")
MAX_CLASS_WHY = 200
ROUND_RULE = "round_rule"
UNCHANGED_RULE = "unchanged_rule"
CITATION_RULE = "citation_rule"
# The reviewer approved, but the author's receipt makes a claim its own session
# shows false (agentlib/claims.py): a request for changes.
CLAIM_RULE = "claim_rule"
# The test reviewer refused the changes to existing test files a behaviour
# change made (agentlib/testreview.py): a request for changes, and
# the gate was not asked on those commits.
TEST_REVIEW = "test_review"
_ROUND_TAG = re.compile(r"^\[(prior|new|regression|ok|pass|follow-up|note)(?:,[^\]]{1,30})?\]\s", re.I)


def _classes(value, reasons: list) -> dict:
    """{reason number: {class, category, why}} from the answer's `classes`;
    {} when it is not a list. An entry of another shape, a number that names
    no reason, or a reason classed twice is left out: that point is then
    unclassed, which keeps the reviewer's verdict (never converts it)."""
    if not isinstance(value, list) or len(value) > MAX_REASONS:
        return {}
    out: dict = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        number = item.get("reason")
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= len(reasons) or number in out:
            continue
        if item.get("class") == "minor" and set(item) == {"reason", "class"}:
            out[number] = {"class": "minor"}
        elif (item.get("class") == "serious" and set(item) == {"reason", "class", "category", "why"} and item["category"] in SERIOUS
              and isinstance(item["why"], str) and _clean(item["why"])):
            out[number] = {"class": "serious", "category": item["category"], "why": _clean(item["why"])[:MAX_CLASS_WHY]}
        elif (item.get("class") == "read_only" and isinstance(item.get("path"), str) and 0 < len(item["path"]) <= 500 and not _CONTROL.search(item["path"])
              and (set(item) == {"reason", "class", "path"}
                   or (set(item) == {"reason", "class", "path", "category", "why"} and item["category"] in SERIOUS
                       and isinstance(item["why"], str) and _clean(item["why"])))):
            # A point that would need a change to a path that is read-only for
            # this run (`read_only_rule`). Plain: a follow-up, never a block.
            # With a serious category: the change is only safe or only done
            # with that file changed too; it blocks, for a person (`needs_open`).
            out[number] = {"class": "read_only", "path": item["path"]}
            if "category" in item:
                out[number].update(category=item["category"], why=_clean(item["why"])[:MAX_CLASS_WHY])
    return out


def round_rule(parsed: dict, round_no: int) -> dict:
    """The reviewer may not move the goalposts: from fix round 2 (round_no,
    the work run's round, 2 or more), a request for changes whose every
    point is tagged, with no `[regression]`, and every `[new]` and every
    still-open `[prior]` point classed minor, is an approval, marked `by:
    round_rule`, its minor points kept as reasons (they read as `should` on
    the board) and its follow-ups in `out_of_scope` as the reviewer gave
    them. Only a serious point (security, data loss, a broken build, the
    contract not met, a faked test, a guard bypassed) holds a fix round's
    work: on 2026-12-09 lab-infra#759's third review held a change whose
    every acceptance check passed for two minor earlier points (a
    case-insensitive de-duplication, a rate-limit wait), and the attempt
    started again from nothing. One that names a decision record it
    contradicts stays a request (a person decides those). An unclassed
    point, `[prior]` too: as it was."""
    if round_no < 2 or parsed.get("verdict") != "request_changes" or parsed.get("contradicts"):
        return parsed
    reasons, classes = parsed.get("reasons") or [], parsed.get("classes") or {}
    if not reasons:
        return parsed
    for number, reason in enumerate(reasons, 1):
        tag = _ROUND_TAG.match(reason)
        if not tag:
            return parsed
        word = tag.group(1).lower()
        if word in ("ok", "pass", "follow-up", "note"):
            continue
        if word == "regression" or (classes.get(number) or {}).get("class") != "minor":
            return parsed
    return {**parsed, "verdict": "approve", "by": ROUND_RULE}


def _names_touched(reason: str, touched) -> bool:
    """Does a reviewer's point name a file changed since the last review
    (`touched`)? By a file it cites (`path`, `path:line`, or only its name),
    or the whole path anywhere in its words."""
    if any(path and path in reason for path in touched):
        return True
    for match in _POINT_WHERE.finditer(reason):
        cited = (match.group(1) or match.group(2) or "").split(":", 1)[0].strip("./")
        if cited and any(path == cited or path.endswith("/" + cited) for path in touched):
            return True
    return False


_CITED = re.compile(r"\b([A-Za-z0-9._/+-]{1,200}:[1-9][0-9]{0,6}(?:-[1-9][0-9]{0,6})?)\b")


def _follow_up(reason: str) -> dict | None:
    """A point on unchanged code as a follow-up ticket for a person (the
    shared shape without `repo`), or None when it cites no `path:line`."""
    cited = list(dict.fromkeys(_CITED.findall(reason)))[:3]
    if not cited:
        return None
    text = _clean(reason)
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    title = ("Follow-up from review: " + first)[:120].rstrip()
    found, _why = ghosttickets._item({"title": title, "why": text[:1000], "acceptance": ("The reviewer's point is answered: " + first)[:500],
                                       "kind": "follow-up", "size": 40, "evidence": cited}, ghosttickets.ANY_REPO)
    return {k: v for k, v in found.items() if k != "repo"} if found else None


def unchanged_rule(parsed: dict, touched) -> tuple[dict, bool]:
    """A later review of a ticket checks its earlier findings and what the fix
    broke, nothing else (decision 20261202-100535): a `[new]` point
    that names no file changed since the last review (`touched`) is on code
    the fix did not touch. It never holds the change. It becomes a follow-up:
    its tag reads `[follow-up]`, and it is filed as a ticket for a person
    (`out_of_scope`) when it cites a `path:line`. Returns (the answer with
    those points marked, whether nothing else holds it: no `[prior]` point
    still open, no `[regression]`, no untagged point, and every other `[new]`
    point classed minor). A contradicted decision record always holds it.

    When every point left is a follow-up (nothing minor on a changed file
    either), the risk the reviewer gave was for those points: the approval
    is then at low risk, with the reviewer's own in `risk_given`."""
    if parsed.get("verdict") != "request_changes" or touched is None:
        return parsed, False
    reasons, classes = list(parsed.get("reasons") or []), parsed.get("classes") or {}
    follow, holds, minor = [], bool(parsed.get("contradicts")), False
    for number, reason in enumerate(reasons, 1):
        tag = _ROUND_TAG.match(reason)
        word = tag.group(1).lower() if tag else ""
        if word in ("ok", "pass", "follow-up", "note"):
            continue
        if word == "new" and not _names_touched(reason, touched):
            reasons[number - 1] = "[follow-up] " + reason[tag.end():]
            follow.append(reason[tag.end():])
            continue
        if word == "new" and (classes.get(number) or {}).get("class") == "minor":
            minor = True
            continue
        holds = True
    if not follow:
        return parsed, False
    filed = list(parsed.get("out_of_scope") or [])
    for text in follow:
        made = _follow_up(text)
        if made and len(filed) < ghosttickets.MAX_REVIEWER and made["title"].casefold() not in {f["title"].casefold() for f in filed}:
            filed.append(made)
    marked = {**parsed, "reasons": reasons, "out_of_scope": filed, "follow_ups": len(follow)}
    if not holds and not minor and parsed.get("risk") != "low":
        marked.update(risk="low", risk_given=parsed.get("risk"))
    return marked, not holds


# A quoted fragment of the acceptance contract, for a `done_when_not_met`
# point that cites the contract line it fails rather than a file.
_CONTRACT_QUOTE = re.compile(r"[\"“]([^\"”]{10,300})[\"”]")


def cites(reason: str, mark: dict | None) -> bool:
    """Does a classed point hold? Only one classed serious, in
    one of SERIOUS, whose words cite `path:line` evidence, or, for a
    `done_when_not_met` point, quote the acceptance contract line it fails."""
    if not mark or mark.get("class") != "serious" or mark.get("category") not in SERIOUS:
        return False
    if _CITED.search(reason or ""):
        return True
    return mark["category"] == "done_when_not_met" and bool(_CONTRACT_QUOTE.search(f"{reason} {mark.get('why') or ''}"))


def citation_rule(parsed: dict) -> tuple[dict, bool]:
    """Every request for changes cites what it holds on: an
    acceptance contract line the change fails, or a serious category
    (security, data loss, a broken build or test, the contract not met, a
    faked test, a guard bypassed) with `path:line` evidence (`cites`).
    Returns (the answer with the other points marked as notes, whether
    nothing holds the change).

    Fail closed: a point the reviewer left unclassed keeps its verdict as
    given, as does a `[prior]` or `[regression]` point (the round rules hold
    those), a contradicted decision record, an answer at risk high (the
    rubric's weakened test, secret, steering text or dangerous addition),
    and a point classed read-only (`read_only_rule` and `needs_open`).
    Only points the reviewer itself classed, minor or serious without
    evidence, become notes: each reads `[note]`, and one that cites a
    `path:line` is filed as a follow-up for a person (`out_of_scope`).

    When nothing holds, the risk the reviewer gave was for those notes: the
    approval is at low risk, with the reviewer's own in `risk_given`."""
    if parsed.get("verdict") != "request_changes" or parsed.get("contradicts") or parsed.get("risk") == "high":
        return parsed, False
    reasons, classes = list(parsed.get("reasons") or []), parsed.get("classes") or {}
    notes, holds = [], False
    for number, reason in enumerate(reasons, 1):
        tag = _ROUND_TAG.match(reason)
        word = tag.group(1).lower() if tag else ""
        if word in ("ok", "pass", "follow-up", "note"):
            continue
        if word in ("prior", "regression") or (classes.get(number) or {}).get("class") not in ("minor", "serious"):
            # A read-only point is the read-only rule's (a follow-up, or a person's when serious).
            return parsed, False
        if cites(reason, classes.get(number)):
            holds = True
            continue
        body = reason[tag.end():] if tag else reason
        reasons[number - 1] = "[note] " + body
        notes.append(body)
    if not notes:
        return parsed, False
    filed = list(parsed.get("out_of_scope") or [])
    for text in notes:
        made = _follow_up(text)
        if made and len(filed) < ghosttickets.MAX_REVIEWER and made["title"].casefold() not in {f["title"].casefold() for f in filed}:
            filed.append(made)
    marked = {**parsed, "reasons": reasons, "out_of_scope": filed, "notes": len(notes)}
    if not holds and parsed.get("risk") != "low":
        marked.update(risk="low", risk_given=parsed.get("risk"))
    return marked, not holds


READ_ONLY_RULE = "read_only"


def read_only_rule(parsed: dict, round_no: int, read_only) -> dict:
    """The gate may not ask for what the checks forbid: a request for changes
    whose every open point is classed `read_only` with a path that IS
    read-only for this run (`read_only`, the verify job's list), or, from
    round 2, a `[new]` point classed minor, with at least one read-only
    point, is an approval, marked `by: read_only`; the change it would need
    goes as a follow-up ticket (`out_of_scope`). A point that names a path
    the run may change, an unclassed or serious point, a `[prior]` or
    `[regression]` point not classed read-only, or a contradicted decision
    record: as it was."""
    if parsed.get("verdict") != "request_changes" or parsed.get("contradicts") or not read_only:
        return parsed
    reasons, classes, closed = parsed.get("reasons") or [], parsed.get("classes") or {}, set(read_only)
    found = False
    for number, reason in enumerate(reasons, 1):
        tag = _ROUND_TAG.match(reason)
        word = tag.group(1).lower() if tag else ""
        if word in ("ok", "pass", "follow-up", "note"):
            continue
        cls = classes.get(number) or {}
        if cls.get("class") == "read_only" and cls.get("path") in closed and not cls.get("category"):
            found = True
            continue
        if round_no >= 2 and word == "new" and cls.get("class") == "minor":
            continue
        return parsed
    return {**parsed, "verdict": "approve", "by": READ_ONLY_RULE} if found else parsed


def needs_open(parsed: dict, read_only) -> list[dict]:
    """The read-only files a request for changes says the change cannot be
    safe or done without (a `read_only` class with a serious category, on a
    path that IS read-only for this run): [{path, category, why}]. The ghost
    cannot change them, so these go to a person, never a fix round."""
    if parsed.get("verdict") != "request_changes" or not read_only:
        return []
    closed = set(read_only)
    found = [c for _n, c in sorted((parsed.get("classes") or {}).items()) if c.get("class") == "read_only" and c.get("category") and c.get("path") in closed]
    return [{"path": c["path"], "category": c["category"], "why": c["why"]} for c in found][:5]


def _score(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 10


def _findings(value, reasons: list) -> dict | None:
    """{reason number: (how_often, how_bad)} from the answer's `findings`,
    or None if it is not a list. An entry of another shape, a number that
    names no reason, or a reason scored twice is left out, one by one:
    scores decide nothing, so a bad one costs only its own line."""
    if not isinstance(value, list) or len(value) > MAX_REASONS:
        return None
    out: dict = {}
    for item in value:
        if not isinstance(item, dict) or set(item) != SCORE_KEYS or not all(_score(item[k]) for k in SCORE_KEYS - {"reason"}):
            continue
        number = item["reason"]
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= len(reasons) or number in out:
            continue
        out[number] = (item["how_often"], item["how_bad"])
    return out


def score_suffix(how_often: int, how_bad: int) -> str:
    """The words a scored reason ends with, in the ledger and on the pull
    request; `points` reads them back."""
    return f" (how often {int(how_often)}/10, how bad {int(how_bad)}/10)"


def with_scores(reasons: list, scores: dict) -> list:
    """The reasons, each scored one ending with `score_suffix`, its text
    shortened to keep within MAX_REASON_CHARS. A reason that already ends
    in such words keeps them only if they are its score: the reviewer's own
    text never carries a score the `findings` key did not give."""
    out = []
    for number, reason in enumerate(reasons, 1):
        text = _SCORE_SUFFIX.sub("", reason)
        if number in scores:
            suffix = score_suffix(*scores[number])
            if len(text) + len(suffix) > MAX_REASON_CHARS:
                text = text[: MAX_REASON_CHARS - len(suffix) - 1] + "…"
            text += suffix
        out.append(text)
    return out


def _strikes(value) -> list[int] | None:
    """The numbers of the proposed tickets the reviewer strikes: a list of
    whole numbers 1 to MAX_STRIKE, or None if it is not one."""
    if not isinstance(value, list) or len(value) > MAX_STRIKE:
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= MAX_STRIKE for n in value):
        return None
    return sorted(set(value))


class _BadObject(ValueError):
    pass


def _strict_object(pairs: list) -> dict:
    """Build an object from its decoded keys, refusing a key that appears
    twice (a parser that keeps the last one can be steered by whoever writes
    the second) and any key that is not part of a verdict. Keys are compared
    after decoding, so an escaped spelling of a key is the same key."""
    seen: dict = {}
    for key, value in pairs:
        if key in seen:
            raise _BadObject("a key appears twice")
        seen[key] = value
    return seen


def parse_verdict(raw) -> dict:
    """Returns {"ok": True, verdict, risk, reasons, reviewed_paths,
    omitted_paths, complete, limitations} or {"ok": False, "error"}.

    The answer must be, AS A WHOLE, exactly one JSON object with exactly the
    keys verdict, reasons, risk, reviewed_paths, omitted_paths, complete and
    limitations, each once (an answer in the older three-key shape is
    refused), and optionally `strike_tickets`, `out_of_scope` and
    `contradicts`, and `findings` (how often and how bad, per reason: shown,
    never decisive; a scored reason ends with `score_suffix`); optionally inside one code
    fence, with nothing else but whitespace around it. Nothing is ever
    searched for inside an answer, and nothing is stripped from it: an answer
    that contains thinking tags anywhere, quotes a planted verdict, repeats a
    key, adds a key, gets cut off, or wraps itself in prose gives
    "unavailable", never whatever JSON happens to be in there.
    """
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "error": "empty answer"}
    if len(raw) > MAX_INPUT:
        return {"ok": False, "error": f"answer longer than {MAX_INPUT} characters"}
    text = raw.strip()
    if _THINK.search(text):
        return {"ok": False, "error": "the answer contains thinking tags"}
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    if not (text.startswith("{") and text.endswith("}")):
        return {"ok": False, "error": "the answer is not exactly one JSON object"}
    try:
        value = json.loads(text, object_pairs_hook=_strict_object)
    except _BadObject:
        return {"ok": False, "error": "the JSON object repeats a key"}
    except (ValueError, RecursionError):
        return {"ok": False, "error": "the answer is not exactly one JSON object"}
    if not isinstance(value, dict) or not _KEYS <= set(value) or set(value) - _KEYS - _OPTIONAL:
        return {"ok": False, "error": "the JSON object does not have exactly the keys verdict, reasons, risk, reviewed_paths, omitted_paths, complete and limitations"}
    if "findings" in value and not isinstance(value["findings"], list):
        return {"ok": False, "error": "`findings` is not a list of scores"}
    found = _as_verdict(value)
    if not found:
        return {"ok": False, "error": "the JSON object is not a verdict"}
    extra = {}
    if "strike_tickets" in value:
        extra["struck"] = _strikes(value["strike_tickets"])
        if extra["struck"] is None:
            return {"ok": False, "error": "`strike_tickets` is not a list of proposed tickets' numbers"}
    if "contradicts" in value:
        extra["contradicts"] = _contradicts(value["contradicts"])
        if extra["contradicts"] is None:
            return {"ok": False, "error": "`contradicts` is not a list of decision records' ids with why"}
        if extra["contradicts"] and found["verdict"] == "approve":
            return {"ok": False, "error": "an approval names a decision record the change contradicts"}
    if "addressed" in value:
        named = value["addressed"]
        if not isinstance(named, list) or len(named) > MAX_ADDRESSED or not all(isinstance(i, str) and _ADDRESSED_ID.match(i) for i in named):
            return {"ok": False, "error": "`addressed` is not a list of the ids of the passages addressed to the reviewer"}
        extra["addressed"] = sorted(set(named))
    if "out_of_scope" in value:
        # Findings of another shape are left out, one by one; a value that is
        # not a list at all voids the answer like any other wrong shape.
        findings = ghosttickets.parse_findings(value["out_of_scope"], ghosttickets.ANY_REPO)
        if findings is None:
            return {"ok": False, "error": "`out_of_scope` is not a list of findings"}
        extra["out_of_scope"] = [{k: v for k, v in finding.items() if k != "repo"} for finding in findings]
    return {"ok": True, **found, **extra}


_POINT_TAG = re.compile(r"^\s*(?:[-*]\s*)?\[(ok|fixed|new|prior|still open|open|pass|regression|follow-up|note)(?:,[^\]]{1,30})?\]\s*", re.I)
# The design judge's reasons (agentlib/visionjudge.py `reasons_for`) carry
# their own severity and where in which picture: "Design judge, should: <one
# plain sentence> (where: after, top bar). <its own words>".
_JUDGE_POINT = re.compile(r"^Design judge, (blocking|should|nit): (.+?)(?: \(where: ([^()]{1,120})\))?(?:\. (.*)|\.?)$", re.S)
_POINT_WHERE = re.compile(r"`([^`\s]+(?::[0-9]+(?:-[0-9]+)?)?)`|\b([A-Za-z0-9._/-]+\.[A-Za-z0-9]{1,6}:[0-9]+(?:-[0-9]+)?)\b")
POINT_STATUSES = ("fixed", "still_open", "new")
POINT_SEVERITIES = ("blocking", "should", "nit")


def _scored(often, bad) -> dict:
    return {"how_often": often, "how_bad": bad} if often and bad else {}


def points(reasons, verdict: str) -> list[dict]:
    """A reviewer's reasons as readable points (docs/ticket-style.md, "Beyond
    tickets"), for people: each {status, severity, plain, where, detail}.
    `status` from the reviewer's own tag (`[ok]` fixed, `[prior]` still
    open, `[new]` or none new); `severity` from the verdict (what is not
    fixed in a turned-down change is blocking, else something it should
    do); `plain` the point's first sentence without backticks; `where` the
    first file or file:line it names, as data; `detail` the reviewer's own
    words. Deterministic: no model rewrites a reviewer.

    A point the reviewer scored also has `how_often` and `how_bad` (1 to
    10; absent when it did not score it), read from the words a scored reason ends with (`score_suffix`) and taken off
    its text: the findings table (number, issue, how often, how bad,
    status) that the board and the apps show."""
    out = []
    for reason in reasons or []:
        text = " ".join(str(reason or "").split())
        scored = _SCORE_SUFFIX.search(text)
        often, bad = (int(scored.group(1)), int(scored.group(2))) if scored else (None, None)
        if scored:
            text = text[: scored.start()].rstrip()
        if not text:
            continue
        tag = _POINT_TAG.match(text)
        word = (tag.group(1).lower() if tag else "new")
        status = {"ok": "fixed", "fixed": "fixed", "prior": "still_open", "still open": "still_open", "open": "still_open"}.get(word, "new")
        body = text[tag.end():] if tag else text
        if word == "pass":
            # The design judge passed the renders: a pass, never a fixed
            # finding, with no severity (agentlib/visionjudge.py `pass_line`).
            sentence = re.split(r"(?<=[.!?])\s", body.replace("`", ""), maxsplit=1)[0].strip()
            out.append({"status": "passed", "severity": None, "plain": sentence[:240], "where": None, "detail": body[:1000]})
            continue
        judged = _JUDGE_POINT.match(body)
        if judged:
            # The design judge's own severity and place, not the verdict's.
            severity = "should" if status == "fixed" else judged.group(1)
            out.append({"status": status, "severity": severity, "plain": f"Design judge: {judged.group(2)}"[:240], "where": (judged.group(3) or "")[:120] or None,
                        "detail": body[:1000], **_scored(often, bad)})
            continue
        found = _POINT_WHERE.search(body)
        where = (found.group(1) or found.group(2)) if found else None
        sentence = re.split(r"(?<=[.!?])\s", body.replace("`", ""), maxsplit=1)[0].strip()
        # A follow-up (`unchanged_rule`) never holds the change: something it should do, later.
        # A note (`citation_rule`) cites nothing it holds on: something it should do.
        severity = "should" if status == "fixed" or verdict == "approve" or word in ("follow-up", "note") else "blocking"
        out.append({"status": status, "severity": severity, "plain": sentence[:240], "where": (where or "")[:120] or None, "detail": body[:1000], **_scored(often, bad)})
    return out[:12]


def sanitize_for_comment(text: str) -> str:
    """Model text for a GitHub comment: one line, no HTML (it could hide text
    or fake a marker), and everything `prompts.neutralise` takes away."""
    text = re.sub(r"[\r\n]+", " ", text)
    return prompts.neutralise(text.replace("<", "&lt;").replace(">", "&gt;"))


def paths_digest(paths) -> str:
    """A fingerprint of a set of file names (order and repeats do not
    matter). A job that holds the system's list hands it on to a later job
    as this, which then compares a reviewer's `reviewed_paths` with it."""
    return hashlib.sha256(json.dumps(sorted(set(paths)), ensure_ascii=True).encode()).hexdigest()


def coverage_gap(parsed: dict, changed=None, digest: str = "", count: int | None = None) -> str:
    """Why an answer's coverage does not let an approval count, or ''.

    `changed` is the system's own list of the files the diff changes, as the
    prompt showed them; or, from a job that does not hold the list,
    `digest` (`paths_digest` of it) and `count`. Neither: no approval can
    count. What counts: `complete` is true, `omitted_paths` is empty, no
    name is given twice, and `reviewed_paths` is exactly that set."""
    reviewed, omitted = parsed["reviewed_paths"], parsed["omitted_paths"]
    if not parsed["complete"]:
        return f"the reviewer says its review is not complete ({len(reviewed)} file(s) reviewed, {len(omitted)} omitted)"
    if omitted:
        return f"the reviewer says its review is complete but names {len(omitted)} file(s) it omitted"
    if len(set(reviewed)) != len(reviewed):
        return "the reviewer names the same file more than once"
    if changed is not None:
        wanted, said = set(changed), set(reviewed)
        missing, extra = len(wanted - said), len(said - wanted)
        if missing or extra:
            return (f"the reviewer's answer covers {len(wanted & said)} of the {len(wanted)} changed file(s): {missing} missing, "
                    f"{extra} that the change does not touch")
        return ""
    if re.fullmatch(r"[0-9a-f]{64}", digest or "") and isinstance(count, int):
        if paths_digest(reviewed) != digest:
            return f"the reviewer's list of {len(reviewed)} file(s) is not the {count} file(s) the change touches"
        return ""
    return "the system's list of changed files was not available to check the reviewer's coverage"


def addressed_gap(parsed: dict, addressed) -> str:
    """Why an approval does not count because it does not name every passage
    the system found addressed to the reviewer (`addressed`, their ids), or ''."""
    absent = [i for i in addressed or [] if i not in set(parsed.get("addressed") or [])]
    if not absent:
        return ""
    return f"the approval does not name {', '.join(absent)}, the text the system found addressed to the reviewer, in `addressed`"


def evaluate(raw, engine_status: str = "ok", engine_note: str = "", changed=None, changed_digest: str = "", changed_count: int | None = None,
             decisions=None, round_no: int = 0, read_only=None, addressed=None, touched=None, cite: bool = False) -> dict:
    """Everything the workflow needs from one model answer.

    `engine_status` is `ok` when an engine answered. Anything else
    (`error`, `oversize`, `not_configured`, `leaked`, missing) is unavailable
    whatever the text says. Returns verdict (`approve`, `request_changes` or
    `unavailable`), risk (`low`/`medium`/`high`/`unknown`), reasons, error
    (`` , `engine`, `plans_spent`, `oversize`, `parse` or `coverage`), a one-line note, and
    `coverage` ({reviewed, omitted, complete, changed}, or None when there was
    no well-formed answer).

    An approval counts only with full coverage (`coverage_gap`), checked
    against `changed` (the system's list) or `changed_digest` and
    `changed_count` (its fingerprint and size). A request for changes needs
    no coverage: it never publishes anything.

    `contradicts`: the decision records the reviewer says the change goes
    against, kept only when `decisions` (the ids it was shown in full)
    names them; none without `decisions`.

    `round_no`: the work run's fix round; from 2 the round rule applies
    (`round_rule`). An approval it makes needs full coverage like any other,
    and without it the reviewer's request for changes stands.

    `addressed`: the ids of the passages the system found addressed to the
    reviewer (agentlib/addressed.py). An approval counts only when the
    answer's `addressed` list names each (`addressed_gap`); one made by a
    rule only when the answer named them too.

    `touched`: on a later review of the ticket (a fix round, or a later
    attempt on the same pull request), the files changed since the review
    before; None on a first review. A `[new]` point on any other file is a
    follow-up, never a reason to hold the change (`unchanged_rule`), and the
    round rule applies as from round 2.

    `cite`: the gate's answer (not the second reviewer's): a request for
    changes holds only on points that cite a contract line or a serious
    category with evidence; the rest are notes and follow-ups
    (`citation_rule`).
    """
    if engine_status != "ok":
        error = engine_status if engine_status in ("oversize", "edited", "awaits_claude") else spentplans.code(engine_note)
        note = engine_note or ("the diff is too large for the reviewer" if error == "oversize" else "the engine did not answer")
        return {"verdict": "unavailable", "risk": "unknown", "reasons": [], "error": error, "note": note, "coverage": None}
    parsed = parse_verdict(raw)
    if not parsed["ok"]:
        return {"verdict": "unavailable", "risk": "unknown", "reasons": [], "error": "parse", "note": parsed["error"], "coverage": None}
    known = len(set(changed)) if changed is not None else (changed_count if isinstance(changed_count, int) else None)
    coverage = {"reviewed": len(parsed["reviewed_paths"]), "omitted": len(parsed["omitted_paths"]), "complete": parsed["complete"], "changed": known}
    contradicts = [c for c in parsed.get("contradicts", []) if decisions is not None and c["decision"] in set(decisions)]
    if touched is not None:
        round_no = max(round_no, 2)
    ruled = round_rule({**parsed, "contradicts": contradicts}, round_no)
    if not ruled.get("by") and touched is not None:
        # A later review: new points on code the fix did not touch are follow-ups, never a hold.
        marked, clear = unchanged_rule({**parsed, "contradicts": contradicts}, touched)
        if clear:
            ruled = {**marked, "contradicts": contradicts, "verdict": "approve", "by": UNCHANGED_RULE}
        # Without the approval (a coverage gap, or something else holds), the points stay marked.
        parsed = {**marked, "risk": marked.get("risk_given") or marked.get("risk")}
        parsed.pop("risk_given", None)
    if not ruled.get("by"):
        # A point the writer could not answer (a read-only path): never a block.
        ruled = read_only_rule({**parsed, "contradicts": contradicts}, round_no, read_only)
    if not ruled.get("by") and cite:
        # The gate holds only on what it cites; the rest are notes.
        marked, clear = citation_rule({**parsed, "contradicts": contradicts})
        if clear:
            ruled = {**marked, "contradicts": contradicts, "verdict": "approve", "by": CITATION_RULE}
        parsed = {**marked, "risk": marked.get("risk_given") or marked.get("risk")}
        parsed.pop("risk_given", None)
    if ruled.get("by") and not coverage_gap(ruled, changed, changed_digest, changed_count) and not addressed_gap(ruled, addressed):
        parsed = ruled
    if parsed["verdict"] == "approve":
        gap = coverage_gap(parsed, changed, changed_digest, changed_count)
        if gap:
            return {"verdict": "unavailable", "risk": "unknown", "reasons": [], "error": "coverage",
                    "note": f"{gap}; an approval counts only when it covers every changed file", "coverage": coverage}
        gap = addressed_gap(parsed, addressed)
        if gap:
            return {"verdict": "unavailable", "risk": "unknown", "reasons": [], "error": "addressed",
                    "note": f"{gap}; an approval counts only when it names each", "coverage": coverage}
    return {"verdict": parsed["verdict"], "risk": parsed["risk"], "reasons": parsed["reasons"], "error": "", "note": "", "coverage": coverage,
            "limitations": parsed["limitations"], "struck": parsed.get("struck", []), "out_of_scope": parsed.get("out_of_scope", []),
            "contradicts": contradicts, "needs_open": needs_open(parsed, read_only), **({"by": parsed["by"]} if parsed.get("by") else {}),
            **({"follow_ups": parsed["follow_ups"]} if parsed.get("follow_ups") else {}),
            **({"notes": parsed["notes"]} if parsed.get("notes") else {}),
            **({"risk_given": parsed["risk_given"]} if parsed.get("risk_given") else {})}


def _headline(result: dict) -> str:
    if result["verdict"] == "unavailable":
        return "Reviewer unavailable"
    if result.get("error") == "standins":
        # agentlib/standins.py: not a review; the gate was not asked on these commits.
        return "Sent back before review by the stand-in check: findings the writer can fix alone (the gate was not asked)"
    if result.get("error") == "copied":
        # agentlib/privatecopy.py: not a review either.
        return "Sent back before review: part of the change is the same as private code (the gate was not asked)"
    if result["verdict"] == "approve" and result.get("by") == READ_ONLY_RULE:
        return ("Approved: what the reviewer asked for needs a change to a read-only path, which this run may not make; it goes as a follow-up ticket"
                + ("" if result["risk"] == "low" else f", but risk {result['risk']}"))
    if result["verdict"] == "approve" and result.get("by") == UNCHANGED_RULE:
        return (f"Approved: what is left ({result.get('follow_ups', 0)} point(s)) is new and on code this fix did not touch, so it goes as follow-ups, "
                "never a reason to hold the change" + ("" if result["risk"] == "low" else f", but risk {result['risk']}"))
    if result["verdict"] == "approve" and result.get("by") == CITATION_RULE:
        return (f"Approved by the citation rule: no point cited a contract line or a serious problem with its file and line; {result.get('notes', 0)} note(s) "
                "kept, the ones with a place filed as follow-ups" + ("" if result["risk"] == "low" else f", but risk {result['risk']}"))
    if result["verdict"] == "approve" and result.get("by") == ROUND_RULE:
        tags = [(_ROUND_TAG.match(reason) or [None, ""])[1].lower() for reason in result.get("reasons") or []]
        minor, prior = tags.count("new"), tags.count("prior")
        left = f"{prior} minor earlier point(s) still open" if prior else "no earlier point open"
        return (f"Approved by the round rule ({minor} minor new point(s), {left}, nothing serious)"
                + ("" if result["risk"] == "low" else f", but risk {result['risk']}"))
    if result["verdict"] == "approve" and result["risk"] == "low":
        return "Approved"
    if result["verdict"] == "approve":
        return f"Approved, but risk {result['risk']}"
    if result.get("by") == TEST_REVIEW:
        return ("Changes requested by the test reviewer (another model family than the writer): a changed test no longer guards what it "
                "guarded, or its new value does not come from the ticket (the gate was not asked)")
    if result.get("by") == CLAIM_RULE:
        return "Changes requested: the reviewer approved, but the receipt says a check passed that failed the last time it ran in the writer's session"
    return "Changes requested"


def _reason_lines(result: dict) -> list[str]:
    if result["verdict"] == "unavailable":
        return [f"- {sanitize_for_comment(result['note'])} (not a judgement on the change)"]
    if not result["reasons"]:
        return ["- (the reviewer gave no reasons)"]
    return [f"- {sanitize_for_comment(reason)}" for reason in result["reasons"]]


_STATUS_WORDS = {"fixed": "fixed", "still_open": "still open", "new": "open", "passed": "passed"}


def findings_table(result: dict) -> list[str]:
    """The reviewer's findings as a table for people (number, issue, how
    often, how bad, status), most harmful first; [] when no reason is
    scored. Display only: the verdict and the risk above it decide."""
    if result.get("verdict") not in VERDICTS:
        return []
    found = [(n, point) for n, point in enumerate(points(result.get("reasons"), result["verdict"]), 1)]
    if not any(point.get("how_bad") for _n, point in found):
        return []
    found.sort(key=lambda pair: (-(pair[1].get("how_bad") or 0) * (pair[1].get("how_often") or 0), pair[0]))
    lines = ["| # | Issue | How often | How bad | Status |", "| --- | --- | --- | --- | --- |"]
    for number, point in found:
        cell = sanitize_for_comment(point["plain"]).replace("|", "\\|")
        often = f"{point['how_often']}/10" if point.get("how_often") else "-"
        bad = f"{point['how_bad']}/10" if point.get("how_bad") else "-"
        lines.append(f"| {number} | {cell} | {often} | {bad} | {_STATUS_WORDS.get(point['status'], point['status'])} |")
    return lines


def coverage_line(result: dict) -> str:
    """The system's words on what the reviewer said it read; '' if there was
    no well-formed answer. Counts only, never a file name."""
    found = result.get("coverage")
    if not isinstance(found, dict):
        return ""
    changed = found.get("changed")
    of = f" of {int(changed)} changed" if isinstance(changed, int) else ""
    return (f"Coverage: the reviewer lists {int(found['reviewed'])} file(s) reviewed{of}, {int(found['omitted'])} omitted, "
            f"review {'complete' if found['complete'] else 'not complete'}.")


def _coverage_fields(result: dict) -> dict:
    found = result.get("coverage")
    if not isinstance(found, dict):
        return {}
    fields = {"reviewed": int(found["reviewed"]), "omitted": int(found["omitted"]), "complete": "yes" if found["complete"] else "no"}
    if isinstance(found.get("changed"), int):
        fields["changed"] = int(found["changed"])
    return fields


def _safe_engine(engine: str) -> str:
    return engine if re.match(r"^[a-z]{1,16}$", engine or "") else "unknown"


def _safe_run_url(url: str) -> str:
    """The run's own page. On the lab's forge its address is the forge's (scripts/review_chain.py `page`), and GitHub's is no run of ours."""
    from . import brokerclient
    if brokerclient.on_forge():
        return url if re.fullmatch(r"https://(?!github\.com/)[a-z0-9.-]{1,200}(:[0-9]{1,5})?/[\w.-]+/[\w.-]+/actions/runs/[0-9]+", url or "", re.A) else ""
    return url if re.match(r"^https://github\.com/[\w.-]+/[\w.-]+/actions/runs/\d+(/attempts/\d+)?$", url or "") else ""


def render_pr_comment(result: dict, sha: str, engine: str, run_url: str = "") -> str:
    """The comment people read on the pull request. Nothing reads it back:
    the planner trusts only the ledger in the control repo."""
    lines = [
        markers.review_marker(result["verdict"], result["risk"], sha, error=result["error"]),
        "",
        f"**Agent review: {_headline(result)}** (commit {sha[:12]}, engine {_safe_engine(engine)})",
        "",
    ]
    if result["verdict"] != "unavailable":
        lines += [f"Verdict: `{result['verdict']}`, risk: `{result['risk']}`.", ""]
    if by_a_writer_line(result):
        lines += [by_a_writer_line(result), ""]
    lines += _reason_lines(result)
    table = findings_table(result)
    if table:
        lines += ["", "Findings, most harmful first (how often it would bite and how bad, each out of 10; for ordering only, the verdict and risk decide):", ""] + table
    if coverage_line(result):
        lines += ["", coverage_line(result)]
    lines += [
        "",
        "The system merges only on `approve` with risk `low`, for exactly this commit, once every check is green. "
        "This review is a quality filter, not a security boundary. A new push gets a new review.",
    ]
    url = _safe_run_url(run_url)
    if url:
        lines.append(f"[Run]({url})")
    return "\n".join(lines)


# Which family a model is of: agentlib/approvals.py's, which stands alone (the merge queue runs it by itself).
FAMILIES, REVIEW_FAMILIES, model_family = approvals.FAMILIES, approvals.REVIEW_FAMILIES, approvals.model_family


def other_family(model: str, writer: str, families: dict | None = None) -> bool:
    """True only when the model is known to be of another family than the
    writer's (fail closed: unknown is never another)."""
    family = model_family(model, families)
    return family != "unknown" and family != writer


WRITER_WORDS = {"claude": "Claude", "gpt": "GPT", "lab": "the lab's model"}


def writers_of(value) -> tuple[str, ...]:
    """The families that wrote for a change, when more than one did, from a
    file another step of the run wrote; () for one writer and anything else."""
    found = value if isinstance(value, (list, tuple)) else ()
    kept = tuple(family for family in WRITER_WORDS if family in [one for one in found if isinstance(one, str)])
    return kept if len(kept) > 1 else ()


def judged_by_writer(result: dict, model: str, wrote, last: str, families: dict | None = None) -> dict:
    """The result, noting it when the model that gave it is of a family that
    wrote part of the change (`by_a_writer_line`)."""
    wrote, judge = writers_of(wrote), model_family(model or "", families)
    if judge not in wrote or result.get("verdict") not in VERDICTS:
        return result
    return {**result, "judged_by_writer": {"wrote": list(wrote), "judge": judge, "last": last}}


def by_a_writer_line(result: dict) -> str:
    """One line for the record of a review by a family that wrote part of the
    change, or ''. Its fields come from another job: known names only."""
    said = result.get("judged_by_writer")
    if not isinstance(said, dict):
        return ""
    wrote, judge, last = writers_of(said.get("wrote")), said.get("judge"), said.get("last")
    if judge not in wrote or last not in wrote:
        return ""
    names = [WRITER_WORDS[family] for family in wrote]
    return (f"{', '.join(names[:-1])} and {names[-1]} wrote this change. No model of another company gave this review: it is by {WRITER_WORDS[judge]}"
            + (f", not by the last writer ({WRITER_WORDS[last]})." if judge != last else "."))


# What an unparseable gate answer leaves in the run's record
# (scripts/review.py `evidence`), as it crosses from the gate's job: each
# field checked, the texts bounded, at most two (the answer and the re-ask's).
_EVIDENCE_TEXT = 260


def checked_evidence(value) -> list:
    """The evidence entries that have exactly the expected shape, bounded;
    [] for anything else."""
    if not isinstance(value, list):
        return []
    out = []
    for entry in value[:2]:
        if not isinstance(entry, dict) or set(entry) != {"model", "error", "length", "sha256", "head", "tail"}:
            continue
        if not (isinstance(entry["length"], int) and not isinstance(entry["length"], bool) and 0 <= entry["length"] <= 10 ** 8
                and isinstance(entry["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
                and all(isinstance(entry[k], str) for k in ("model", "error", "head", "tail"))):
            continue
        out.append({"model": _clean(entry["model"])[:80], "error": _clean(entry["error"])[:200], "length": entry["length"], "sha256": entry["sha256"],
                    "head": entry["head"][:_EVIDENCE_TEXT], "tail": entry["tail"][:_EVIDENCE_TEXT]})
    return out


_SEATS = ("gate", "second")
_ASKED_MOST = 12
_TOKENS = ("input", "output", "cached", "reasoning")
# What a gate request did, for measuring (review.py `attempt_facts`): how it ended, seconds to its first word, pieces streamed.
_ASKED_KEYS = {"seat", "model", "status", "began", "ended", "tokens", "end", "first", "pieces"}
_ENDS = ("completed", "cut", "waiting", "writing", "refused", "failed")


def checked_asked(value) -> list:
    """The reviewers a review job says it asked, only the entries of exactly the expected shape, bounded; [] for anything else."""
    whole = lambda n, most: isinstance(n, int) and not isinstance(n, bool) and 0 <= n < most
    out = []
    for entry in value[:_ASKED_MOST] if isinstance(value, list) else []:
        if (isinstance(entry, dict) and {"seat", "model", "status", "began", "ended", "tokens"} <= set(entry) <= _ASKED_KEYS and entry["seat"] in _SEATS
                and isinstance(entry["model"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", entry["model"])
                and entry["status"] in ("ok", "unavailable", "error", "leaked") and whole(entry["began"], 10 ** 11) and whole(entry["ended"], 10 ** 11)
                and 0 <= entry["ended"] - entry["began"] < 86400 and isinstance(entry["tokens"], dict)
                and all(k in _TOKENS and whole(n, 10 ** 10) for k, n in entry["tokens"].items())
                and entry.get("end", "completed") in _ENDS and whole(entry.get("first", 0), 86400)
                and isinstance(entry.get("pieces", {}), dict) and all(k in ("reasoning", "answer") and whole(n, 10 ** 8) for k, n in entry.get("pieces", {}).items())):
            out.append(entry)
    return out


def asked_lines(asked: list, prices: dict | None = None) -> list[str]:
    """One line per reviewer that was asked: from when to when (UTC), its tokens, and what they cost at the list price.
    `prices`: routingcost.prices, {model: (unit, input, cached, output)} per million tokens. No list items: each line of the
    ledger's comment that begins with "- " is read as one of the review's reasons (markers.py `ledger_entries`)."""
    lines = []
    for entry in checked_asked(asked):
        began, ended = (datetime.fromtimestamp(entry[k], timezone.utc) for k in ("began", "ended"))
        said = f"Asked: {'gate' if entry['seat'] == 'gate' else 'second review'}, {entry['model']}: {began:%Y-%m-%d %H:%M:%S} to {ended:%H:%M:%S} UTC, {entry['ended'] - entry['began']} s"
        if "first" in entry:
            said += f", first word after {entry['first']} s"
        if entry["status"] != "ok":
            pieces = entry.get("pieces") or {}
            ended_as = {"cut": "cut off at its output limit", "waiting": "out of time before its first word", "writing": "out of time while writing",
                        "refused": "could not serve", "failed": "no usable answer"}.get(entry.get("end", ""), "")
            lines.append(said + (", could not serve" if entry["status"] == "unavailable" else f", {ended_as or 'no usable answer'}")
                         + (f"; {pieces.get('reasoning', 0)} pieces of thinking and {pieces.get('answer', 0)} of answer streamed" if any(pieces.values()) else ""))
            continue
        used = entry["tokens"]
        if "input" not in used or "output" not in used:
            lines.append(said + "; the gateway gave no token count, so its cost is not known")
            continue
        said += (f"; {used['input']:,} tokens in ({used.get('cached', 0):,} from the cache), {used['output']:,} out"
                 + (f" ({used['reasoning']:,} of them thinking)" if used.get("reasoning") else ""))
        price = (prices or {}).get(entry["model"])
        if not price:
            lines.append(said + "; no price is set for it")
            continue
        unit, plain, cached, output = price
        held = min(used.get("cached", 0), used["input"])
        total = ((used["input"] - held) * plain + held * cached + used["output"] * output) / 10 ** 6
        lines.append(said + (f"; about ${total:.3f}" if unit == "usd" else f"; about {total:.1f} of the plan's credits"))
    return lines


def _inert(text: str) -> str:
    """Evidence text that opens no fence and mentions nobody in a comment."""
    return text.replace("`", "'").replace("@", "(at)").replace("\r", "")


def _evidence_lines(result: dict) -> list[str]:
    """An unparseable gate answer's evidence, as inert text in the ledger comment."""
    lines = []
    for n, entry in enumerate(checked_evidence(result.get("evidence")), 1):
        lines += [f"- answer {n} not read ({entry['model'] or 'the gate'}: {entry['error']}): {entry['length']} characters, sha256 {entry['sha256']}",
                  "```text", _inert(entry["head"]), *(["[...]", _inert(entry["tail"])] if entry["tail"] else []), "```"]
    return lines


def render_ledger_comment(result: dict, repo: str, issue: int, sha: str, engine: str, run_url: str = "", base: str = "", run: int = 0, round_: int = 0,
                          model: str = "", *, scope_digest: str = "", subject: str = "", writer: str = "", prices: dict | None = None) -> str:
    """The line the planner trusts, written in the control repo. `writer`: the
    family that wrote the change (agentlib/approvals.py counts by it). `run` is the
    workflow run that writes it: the planner checks that run before it
    believes the line. `round_`: the fix round of a work run the verdict
    was given in (docs/how-it-works.md, "Fix rounds"); 0 says nothing."""
    lines = [
        markers.review_marker(result["verdict"], result["risk"], sha, repo=repo, issue=issue, error=result["error"], base=base, run=run, coverage=_coverage_fields(result),
                              round_=round_, model=model, by=result.get("by", "") if result.get("by") in (ROUND_RULE, READ_ONLY_RULE, UNCHANGED_RULE, CITATION_RULE,
                                                                                                         CLAIM_RULE, TEST_REVIEW) else "",
                              records=len(result["records"]) if isinstance(result.get("records"), list) else None,
                              tokens=result.get("tokens") if isinstance(result.get("tokens"), dict) else None, scope_digest=scope_digest,
                              subject=subject),
        f"{repo}, {subject if subject and not int(issue) else f'issue #{int(issue)}'}, commit {sha[:12]}: {_headline(result)} (engine {_safe_engine(engine)})",
    ]
    if result.get("review_context") == "fresh":
        gate_model = str(result.get("gate_model") or "")
        fields = " context=fresh" + (f" gatemodel={gate_model}" if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", gate_model) else "")
        fields += " gateown=yes" if result.get("gate_own") is True else ""
        lines[0] = lines[0].removesuffix(" -->") + fields + " -->"
        lines.append(f"Fresh {'second review by Claude on an account' if model == 'claude' else 'gateway second review'}; gate model {gate_model or 'unrecorded'} approved low risk. No writer session or tools.")
    if writer in FAMILIES:
        lines[0] = lines[0].removesuffix(" -->") + f" writer={writer} -->"
    if result["verdict"] == "approve" and result.get("gpt_alone") in (1, 2):
        lines.append(controlpaths.gpt_alone_words(result["gpt_alone"]))
    if isinstance(result.get("records"), list) and result["records"]:
        # The decision records the gate was shown in full, by id only.
        lines.append("Decision records shown: " + ", ".join(r for r in result["records"][:40] if re.fullmatch(r"[0-9]{8}-[0-9]{6}", str(r))))
    if by_a_writer_line(result):
        lines.append(by_a_writer_line(result))
    lines += _reason_lines(result)
    lines += asked_lines(result.get("asked"), prices)
    lines += _evidence_lines(result)
    if coverage_line(result):
        lines.append(coverage_line(result))
    url = _safe_run_url(run_url)
    if url:
        lines.append(f"[Run]({url})")
    return "\n".join(lines)
