"""Scout ideas as scored experiments (ticket 719; docs/schedules.md, "The
experiments").

An idea from a scout that changes how the reviewer judges comes as a small
experiment, not an opinion: the exact change to one prompt, and the replay
set it should improve. In the ticket's text:

    ## Experiment

    ```json
    {"target": "prompts/review.md", "find": "<exact text>", "replace": "<new text>",
     "set": "capability", "should": "<one line: what it should do better>"}
    ```

The `experiments` job (scripts/schedule.py, kind `experiments`) replays the
cases (agentlib/replaycases.py) with today's prompt and with the change, and
keeps it only when it gets more of its set right and is no worse anywhere
(`decide`). Its line in the `Experiments` ledger here says kept or dropped,
with the numbers; the ticket gets the scorecard, a dropped one is closed,
and the planner starts an experiment ticket only once its line says kept.

An experiment must learn a rule, not its cases (control#5504): a rule whose
text names what only the replay cases have (a changed file, an identifier,
a quoted string, a case's ticket) is dropped before any case is asked
(`copied`); each replayed case says whether the rule changed the gate's
outcome (`effects`); and an exact `find` with an empty `replace` puts a rule
up for removal (`removes`), kept when taking it out is no worse anywhere.

Only what the replay suite can score is a target today: the gate's rubric.
Code decides; no model reads the outcome. Standard library only.

A proposed company decision is replayed the same way (ticket 4230; docs/
schedules.md, "Decision examples"): a pull request of this repository that
adds a decision record names two merged changes, `Should flag:` and `Should
pass:` (docs/decisions/README.md). The job asks the gate on each twice, with
the records in force and with the proposed one added, and the four answers
go in one comment on that pull request (`decision_card`). An example that is
not named, cannot be read or got no answer makes the card incomplete, never
a pass (`decision_decide`).
"""

from __future__ import annotations

import hashlib
import json
import re

from . import markers, prompts, replaycases

__all__ = ["SCORABLE", "SETS", "TITLE", "BODY", "MONTHS", "parse", "section", "fingerprint", "apply", "pick", "decide", "errors",
           "copied", "effects", "removes", "scorecard", "comment", "lines",
           "kept_for", "MAX_CASES", "MAX_PER_RUN", "FILE", "DECISION_LABELS", "DECISIONS_PER_RUN", "decision_examples", "decision_version",
           "decision_decide", "decision_card"]

SCORABLE = ("prompts/review.md",)
SETS = ("regression", "capability", "all")
TITLE = "Experiments"
BODY = ("Scored experiments (docs/schedules.md, \"The experiments\"): one comment per experiment ticket and version, written by the "
        "experiments job after it replayed the cases. Written by the job only. Do not edit.")
MONTHS = 3
FILE = "_experiments.json"
MAX_CASES = 8           # cases replayed per experiment: each is asked twice
MAX_PER_RUN = 2         # experiments scored in one run
SILENT_RUNS = 3         # a case with no verdict in this many runs that got others is left out, if its set has another
MAX_TEXT = 4000         # the find and the replace, each
_HEADING = re.compile(r"^(?:#{2,3}\s*)?Experiment:?\s*$", re.M | re.I)
_LINE = re.compile(r"\A<!-- agent-experiment repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) version=([0-9a-f]{16}) outcome=(kept|dropped|part) "
                   r"run=([0-9]{1,15}) -->\n```json\n([^\n]{2,20000})\n```")
_CASE = re.compile(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}(@[0-9a-f]{12})?")
_EDIT_SLACK_SECONDS = 2


def parse(text: str) -> dict | None:
    """The experiment a ticket's text carries, strict, or None: a heading
    `## Experiment`, then one fenced JSON object with exactly target, find,
    replace, set and should; a target the suite can score; find and
    replace different, each at most MAX_TEXT characters (an empty find
    adds the replace at the end; an empty replace with an exact find
    removes that text, `removes`)."""
    text = str(text or "")
    found = _HEADING.search(text)
    if not found:
        return None
    # The first JSON object after the heading, fenced or not: a tracker that
    # keeps text as HTML may hand the block back without its fence.
    start = text.find("{", found.end())
    if start < 0 or start - found.end() > 200:
        return None
    try:
        data, _end = json.JSONDecoder().raw_decode(text[start:start + 20000])
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"target", "find", "replace", "set", "should"}:
        return None
    if data["target"] not in SCORABLE or data["set"] not in SETS:
        return None
    if not all(isinstance(data[k], str) for k in ("find", "replace", "should")) or data["find"] == data["replace"]:
        return None
    if not data["replace"].strip():
        if not data["find"].strip():
            return None
        data["replace"] = ""
    if len(data["find"]) > MAX_TEXT or len(data["replace"]) > MAX_TEXT or not 1 <= len(data["should"].strip()) <= 300:
        return None
    return {"target": data["target"], "find": data["find"], "replace": data["replace"], "set": data["set"], "should": " ".join(data["should"].split())}


def section(experiment: dict) -> dict:
    """The experiment as a section of a ticket's document
    (agentlib/ticketstyle.py `document`): its heading, and its JSON on one
    line, which survives a tracker that keeps text as HTML."""
    return {"heading": "Experiment", "text": json.dumps({k: experiment[k] for k in ("target", "find", "replace", "set", "should")}, ensure_ascii=True)}


def removes(experiment: dict) -> bool:
    """The experiment takes a rule out: an exact `find`, nothing in its place."""
    return bool(experiment.get("find")) and not str(experiment.get("replace") or "").strip()


def fingerprint(experiment: dict) -> str:
    """The experiment's version: a changed change is scored again."""
    raw = json.dumps({k: experiment[k] for k in ("target", "find", "replace", "set")}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def apply(today: str, experiment: dict) -> str | None:
    """Today's target with the change made, or None when the text to find
    is not in it exactly once (the target moved on: the experiment says
    so and is not scored). An empty `find` adds `replace` at the end, as a
    paragraph of its own: a scout that reads only the web cannot quote
    today's rubric, but it can add a rule to it. An empty `replace` takes
    the found text out (`removes`)."""
    if experiment["find"] == "":
        return today.rstrip("\n") + "\n\n" + experiment["replace"].strip() + "\n"
    if today.count(experiment["find"]) != 1:
        return None
    return today.replace(experiment["find"], experiment["replace"])


def pick(cases: list[dict], set_: str, most: int = MAX_CASES) -> list[dict]:
    """The cases to replay: the experiment's set first, then the other set
    (a change must not break what works), newest first, at most `most`."""
    if set_ == "all":
        return cases[:most]
    own = [c for c in cases if c["set"] == set_]
    other = [c for c in cases if c["set"] != set_]
    first = own[: max(1, (most * 3) // 4)] if own else []
    return first + other[: most - len(first)]


def decide(cases: list[dict], baseline: dict, candidate: dict, set_: str, removal: bool = False) -> tuple[str, str]:
    """(kept | dropped, why), from the two judges' verdicts by case id.
    Kept only when the change gets more of its set right than today's
    prompt, is no worse on all of them (replaycases.compare), and gets
    none of the other set wrong that today's prompt gets right. A removal
    (`removes`) need not get more right: it is kept when taking the rule
    out is no worse anywhere."""
    own = [c for c in cases if set_ == "all" or c["set"] == set_]
    before, after = replaycases.score(own, baseline), replaycases.score(own, candidate)
    whole_before, whole_after = replaycases.score(cases, baseline), replaycases.score(cases, candidate)
    worse, words = replaycases.compare(whole_before, whole_after)
    if not own or not after["answered"]:
        return "dropped", f"no case of its set ({set_}) could be replayed, so nothing shows it helps"
    if worse:
        return "dropped", f"it scores worse on the replayed cases ({words})"
    for other in sorted({c["set"] for c in cases} - ({set_} if set_ != "all" else set())):
        theirs = [c for c in cases if c["set"] == other]
        lost = replaycases.score(theirs, baseline)["right"] - replaycases.score(theirs, candidate)["right"]
        if lost > 0:
            return "dropped", f"it gets {lost} {other} case(s) wrong that today's prompt gets right"
    if removal:
        # No trade: a removal that makes any case wrong that today's rubric gets right is dropped, whatever it fixes elsewhere.
        broke = sorted(i for i, e in effects(cases, baseline, candidate).items() if e == "broke")
        if broke:
            return "dropped", f"without the rule it gets {len(broke)} case(s) wrong that today's prompt gets right ({', '.join(broke[:5])})"
        if after["right"] < before["right"]:
            return "dropped", (f"without the rule it gets less of its set ({set_}) right: {after['right']} of {after['answered']} against "
                               f"today's {before['right']} of {before['answered']}")
        return "kept", (f"without the rule it gets as much of its set ({set_}) right, {after['right']} of {after['answered']} against today's "
                        f"{before['right']} of {before['answered']}, and is no worse on the rest ({words})")
    if after["right"] <= before["right"]:
        return "dropped", (f"it gets no more of its set ({set_}) right: {after['right']} of {after['answered']} against today's "
                           f"{before['right']} of {before['answered']}")
    return "kept", (f"it gets more of its set ({set_}) right, {after['right']} of {after['answered']} against today's {before['right']} of "
                    f"{before['answered']}, and is no worse on the rest ({words})")


def effects(cases: list[dict], baseline: dict, candidate: dict) -> dict:
    """Whether the change changed each case's outcome, by case id: `fixed`
    (now right, today's wrong), `broke` (now wrong, today's right),
    `changed` (another verdict, neither right) or `none` (the same verdict:
    on that case the rule did nothing). A case without both verdicts has
    no effect to tell and is left out."""
    out = {}
    for c in cases:
        before, after = baseline.get(c["id"]), candidate.get(c["id"])
        if before is None or after is None:
            continue
        want = replaycases.expected(c)[2]
        out[c["id"]] = ("none" if before == after else "fixed" if after == want else "broke" if before == want else "changed")
    return out


# What a rule could copy from a case: a path, a file name, a snake_case or
# lowerCamel identifier or a call, a ticket like app#12, a quoted string; a
# PascalCase name only when the case's code has it (prose is full of
# product names); and every changed file by its path or base name.
_PASCAL = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+\b")
_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
_FILE = re.compile(r"\b[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.[A-Za-z][A-Za-z0-9]{0,5}\b")
_IDENT = re.compile(r"\b(?:[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[A-Za-z_][A-Za-z0-9_]*\(\))")
_TICKET = re.compile(r"[A-Za-z0-9._-]*#[0-9]+\b")
_QUOTED = re.compile(r"`([^`\n]{4,200})`|\"([^\"\n]{4,200})\"|\u201c([^\u201d\n]{4,200})\u201d")
MIN_TOKEN = 5           # shorter unquoted names (e.g., i.e., a.b) are too common to say a case was copied


def _tokens(text: str) -> list[str]:
    found, quoted = [], []
    for match in _QUOTED.finditer(text):
        quoted.append(next(g for g in match.groups() if g).strip().rstrip("."))
    for pattern in (_PATH, _FILE, _IDENT, _TICKET):
        found += [m.group(0).rstrip(".-") for m in pattern.finditer(text)]
    out = []
    for token in quoted + found:
        if token and token not in out and (token in quoted or len(token) >= MIN_TOKEN or _TICKET.fullmatch(token)):
            out.append(token)
    return out


def _named(text: str, name: str) -> bool:
    """`name` stands in `text` as a name of its own, not inside a longer one
    (a base name at the end of a path, after its `/`, is the same file)."""
    return re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w/-]|\.\w)", text) is not None


def copied(experiment: dict, cases: list[dict], today: str) -> list[str]:
    """What the change's new text copies from the replay cases: each name,
    identifier, file or quoted string in its `replace` that a case's
    material has (the issue, the diff, the changed files and their base
    names, the case's ticket) and today's rubric does not. A rule that
    names what only its cases have may score by remembering them, so it is
    dropped before replay. Empty for a removal (it adds no text)."""
    text = str(experiment.get("replace") or "")
    if not text.strip():
        return []
    material, code, files = [], [], []
    for c in cases:
        shown = c.get("shown") if isinstance(c.get("shown"), dict) else {}
        changed = [str(f) for f in shown.get("changed") or [] if f]
        names = changed + [f.rsplit("/", 1)[-1] for f in changed]
        material += [str(shown.get(k) or "") for k in ("title", "body", "diff")] + names
        material += [str(c.get("id") or ""), f"#{c.get('issue')}", f"#{c.get('pr')}"]
        code += [str(shown.get("diff") or "")] + names
        files += [n for n in names if n]   # every changed path and base name, however short (bin/uv names uv)
    blob, code_blob, today = "\n".join(material), "\n".join(code), str(today or "")
    # Today's rubric exempts only what it names itself, as a name of its own (data.pyc there does not name a.py).
    found = [token for token in _tokens(text) if token in blob and not _named(today, token)]
    found += [m.group(0) for m in _PASCAL.finditer(text) if m.group(0) in code_blob and not _named(today, m.group(0))]
    found += [name for name in dict.fromkeys(files) if _named(text, name) and not _named(today, name)]
    found = list(dict.fromkeys(found))
    # A file's base name inside its path is the same copy, said once.
    return [token for token in found if not any(token != other and token in other for other in found)]


def errors(cases: list[dict], verdicts: dict) -> dict:
    """A judge's two kinds of wrong answer on the cases it answered:
    {missed_defects, needless_blocks}. A missed defect is an approval of a
    case that should have gone back (replaycases.expected says
    request_changes: a capability or outcome case); a needless block is a
    request for changes on a case that merged clean (expected says approve:
    a regression case). Counts only, never a case by name. An unanswered
    case is neither."""
    missed = needless = 0
    for case in cases:
        said, want = verdicts.get(case["id"]), replaycases.expected(case)[2]
        if said == "approve" and want == "request_changes":
            missed += 1
        elif said == "request_changes" and want == "approve":
            needless += 1
    return {"missed_defects": missed, "needless_blocks": needless}


def scorecard(repo: str, issue: int, experiment: dict, outcome: str, why: str, cases: list[dict], baseline: dict, candidate: dict) -> str:
    """The comment on the experiment's ticket, and its part of the digest:
    each case with today's verdict, the change's, and its effect."""
    effect = effects(cases, baseline, candidate)
    today, change = errors(cases, baseline), errors(cases, candidate)
    rows = "\n".join(f"| {c['id']} | {c['set']} | {replaycases.expected(c)[2]} | {baseline.get(c['id'], '-')} | {candidate.get(c['id'], '-')} "
                     f"| {effect.get(c['id'], '-')} |" for c in cases)
    kind = "It removes a rule from" if removes(experiment) else "Target"
    return (f"### Experiment {repo}#{int(issue)}: {outcome}\n\n"
            f"It should: {prompts.one_line(experiment['should'], 300)}. {kind} `{experiment['target']}`, set `{experiment['set']}`.\n\n"
            f"**{'Kept' if outcome == 'kept' else 'Dropped'}**: {why}.\n\n"
            f"Missed defects (approved, should have gone back): today {today['missed_defects']}, with the change {change['missed_defects']}. "
            f"Unnecessary blocks (sent back, merged clean): today {today['needless_blocks']}, with the change {change['needless_blocks']}.\n\n"
            "| Case | Set | Expected | Today | With the change | Effect |\n| --- | --- | --- | --- | --- | --- |\n" + rows + "\n")


def _escaped(data) -> str:
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def comment(repo: str, issue: int, version: str, outcome: str, run: int, numbers: dict) -> str:
    """One line of the Experiments ledger."""
    if outcome == "part" and not part_ok(numbers):
        raise ValueError("bad answers of an unfinished experiment")
    if outcome not in ("kept", "dropped", "part") or not re.fullmatch(r"[0-9a-f]{16}", version or "") or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo or ""):
        raise ValueError("bad Experiments ledger line")
    return f"<!-- agent-experiment repo={repo} issue={int(issue)} version={version} outcome={outcome} run={int(run)} -->\n```json\n{_escaped(numbers)}\n```"


def rubric_id(text: str) -> str:
    """Which prompt the answers of an unfinished experiment were given with."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def part_ok(numbers) -> bool:
    """Whether these are the answers of a run that ended before its last case: {rubric, cases, answers: {case id: [today's verdict,
    the change's], or for a measure the kinds the check found}, and `silent`: {case id: runs that had answers and none for it}}."""
    if not isinstance(numbers, dict) or not re.fullmatch(r"[0-9a-f]{16}", str(numbers.get("rubric") or "")):
        return False
    cases, answers, silent = numbers.get("cases"), numbers.get("answers"), numbers.get("silent", {})
    if not isinstance(silent, dict) or len(silent) > 200 or not all(
            isinstance(i, str) and _CASE.fullmatch(i) and isinstance(n, int) and not isinstance(n, bool) and 0 < n < 1000 for i, n in silent.items()):
        return False
    return (isinstance(cases, list) and len(cases) <= MAX_CASES and isinstance(answers, dict) and len(answers) <= 200
            and all(isinstance(i, str) and _CASE.fullmatch(i) for i in [*cases, *answers])
            and all(re.fullmatch(r"[a-z, -]{0,200}", a) if isinstance(a, str) else isinstance(a, list) and len(a) == 2 and all(v in _VERDICTS for v in a)
                    for a in answers.values()))


def heard_out(silent: dict, answered: set, own: set) -> set:
    """The cases that are asked no more: silent in SILENT_RUNS runs that got
    other answers. None while no case of the change's own set has an answer:
    a change nobody judged on what it is for is neither kept nor dropped."""
    return {i for i, n in silent.items() if n >= SILENT_RUNS} if answered & own else set()


def parts(comments: list, author: str) -> dict:
    """The answers kept of experiments and measures that did not fit in one run, the newest of each: {(issue, version): numbers}."""
    return {(line["issue"], line["version"]): line["numbers"] for line in lines(comments, author, unfinished=True) if part_ok(line["numbers"])}


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def lines(comments: list, author: str, unfinished: bool = False) -> list[dict]:
    """Every well-formed line `author` wrote and never edited, oldest first,
    each (repo, issue, version) once (the first): {repo, issue, version,
    outcome, run, at, numbers}. With `unfinished`, those of runs that had no
    room for every case instead, each of them (`parts`). Whether the run that
    wrote it checks out is the caller's to ask."""
    out, seen = [], set()
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match or (match.group(4) == "part") != unfinished:
            continue
        try:
            numbers = json.loads(match.group(6))
            at = markers.parse_time(entry["created_at"])
        except (ValueError, KeyError, TypeError):
            continue
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "version": match.group(3), "outcome": match.group(4),
                    "run": int(match.group(5)), "at": at, "numbers": numbers if isinstance(numbers, dict) else {}})
    out.sort(key=lambda line: line["at"])
    kept = []
    for line in out:
        key = (line["repo"], line["issue"], line["version"])
        if unfinished or key not in seen:
            seen.add(key)
            kept.append(line)
    return kept


def kept_for(ledger: list[dict], repo: str, issue: int, version: str) -> str:
    """This experiment version's outcome on the ledger: kept, dropped, or ''
    (not scored yet)."""
    line = next((l for l in ledger if l["repo"] == repo and l["issue"] == issue and l["version"] == version), None)
    return line["outcome"] if line else ""


# ------------------------------------------------------- decision examples

DECISION_LABELS = (("flag", "Should flag"), ("pass", "Should pass"))
DECISIONS_PER_RUN = 2   # proposed records replayed in one run: each asks the gate four times
_EXAMPLE = re.compile(r"^(Should flag|Should pass):[ \t]*([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})[ \t]*$", re.M)
_WANTED = {"flag": "request_changes", "pass": "approve"}
_VERDICTS = ("approve", "request_changes")


def decision_examples(body: str) -> dict:
    """The two merged changes a decision record names, from its body:
    {"flag": (owner, repo, number) or None, "pass": ...}. Only a line of
    exactly the template's shape counts (the placeholder `<owner>/<repo>#<PR
    number>` does not); the first of each label."""
    found = {"flag": None, "pass": None}
    for match in _EXAMPLE.finditer(str(body or "").replace("\r\n", "\n")):
        label = "flag" if match.group(1) == "Should flag" else "pass"
        if found[label] is None:
            found[label] = (match.group(2), match.group(3), int(match.group(4)))
    return found


def decision_version(path: str, text: str) -> str:
    """The proposed record's version: its path and text. An edited record
    is replayed again; a new commit that leaves it as it was is not."""
    raw = json.dumps({"path": path, "text": str(text or "").replace("\r\n", "\n")}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def decision_decide(rows: list[dict]) -> tuple[str, str]:
    """(as cited | not as cited | incomplete, why), from the two examples'
    rows ({label, ref, unread, without, with}). Incomplete whenever an
    example is missing, was not read or either answer is not a verdict:
    an incomplete run never reads as a pass. As cited only when, with the
    proposed decision, the change to flag is sent back and the change to
    pass is approved."""
    by = {r.get("label"): r for r in rows if isinstance(r, dict)}
    missing = []
    for label, words in DECISION_LABELS:
        row = by.get(label)
        if row is None or not row.get("ref"):
            missing.append(f"no `{words}:` change is named")
        elif row.get("unread"):
            missing.append(f"{row['ref']} ({words.lower()}) could not be read: {prompts.one_line(str(row['unread']), 200)}")
        elif row.get("without") not in _VERDICTS or row.get("with") not in _VERDICTS:
            missing.append(f"{row['ref']} ({words.lower()}) got no verdict from the gate "
                           f"{'without' if row.get('without') not in _VERDICTS else 'with'} the decision")
    if missing:
        return "incomplete", "; ".join(missing)
    wrong = [f"{by[label]['ref']} ({words.lower()}) was answered {by[label]['with']} with the decision"
             for label, words in DECISION_LABELS if by[label]["with"] != _WANTED[label]]
    if wrong:
        return "not as cited", "; ".join(wrong)
    return "as cited", "with the decision the gate sends back the change to flag and approves the change to pass"


def decision_card(repo: str, pr: int, record: dict, rows: list[dict], outcome: str, why: str) -> str:
    """The comment on the decision's pull request: the four results, the
    outcome, and why. The record's title is the author's words, cut to one
    line."""
    by = {r.get("label"): r for r in rows if isinstance(r, dict)}
    lines = []
    for label, words in DECISION_LABELS:
        row = by.get(label) or {}
        ref = row.get("ref") or "not named"
        if not row.get("ref") or row.get("unread"):
            without = with_ = "not replayed"
        else:
            without, with_ = row.get("without") or "unavailable", row.get("with") or "unavailable"
        held = ("yes" if with_ == _WANTED[label] else "no") if with_ in _VERDICTS and without in _VERDICTS else "unknown"
        lines.append(f"| {ref} | {words.lower()} ({_WANTED[label]}) | {without} | {with_} | {held} |")
    notes = [f"- {r['ref']}: the proposed record does not apply to this change (its `Applies to:` line), so the gate was not shown it."
             for r in rows if isinstance(r, dict) and r.get("ref") and not r.get("unread") and r.get("applies") is False]
    head = {"as cited": "As cited", "not as cited": "Not as cited", "incomplete": "Incomplete"}.get(outcome, "Incomplete")
    tail = ("\n\nAn incomplete replay is not a pass: the examples above that were not replayed say why."
            if outcome == "incomplete" else "")
    return (f"### Decision examples {repo}#{int(pr)}: {outcome}\n\n"
            f"Proposed record: {record.get('id', '?')} \u2014 {prompts.one_line(str(record.get('title') or ''), 200)}.\n\n"
            "The gate was asked on each cited change twice: with the decision records in force (without the decision) and with the "
            "proposed record added (with the decision).\n\n"
            "| Change | Cited as | Without the decision | With the decision | As cited |\n| --- | --- | --- | --- | --- |\n"
            + "\n".join(lines) + "\n\n"
            + (("\n".join(notes) + "\n\n") if notes else "")
            + f"**{head}**: {prompts.one_line(why, 600)}.{tail}\n")
