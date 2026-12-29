"""The size check (docs/how-it-works.md, "The size check"; policy.yml `split:`).

A ticket too wide for one attempt used to be started, written, reviewed,
sent back, fixed, reviewed again, restarted clean, and finally marked stuck
for a person: several starts and reviews burned, and a "stuck" card. This
asks first, cheaply, whether a ticket is one outcome a ghost can finish in
one attempt with one proof that it is done, and asks again, with what the
reviews objected to, before a ticket that was sent back for the last time
goes to a person.

    before the first start      key size/<repo>/<issue>/<epoch>
    after the last review       key narrow/<repo>/<issue>/<epoch>
    a big ticket's plan         key plan/<repo>/<issue>/<epoch>
    work that belongs in        key elsewhere/<repo>/<issue>/<epoch>
      another repository        (agentlib/otherrepo.py; no model is asked)

Who does what. Nothing a model writes decides anything here:

  the tick       lists the tickets to check in the status feed
                 (`size_check`), with facts it already has: the ticket's
                 title and text, the repository's size limits, how similar
                 tickets ended, open and recently closed tickets with the
                 same words (`candidates`), and for a narrowing the
                 reviews' findings. It waits for the answer, at most
                 `split.wait_minutes`; then it starts the ticket whole (or,
                 after the reviews, marks it stuck as before).
  the lead       reads each one once with the local model through the
                 lab's gateway and hands its one JSON object to the broker
                 as a request of kind `size` (lead/sizing.py).
  the tick       decides by code (`judge`): a split needs 2 to
                 `split.max_children` parts (a narrowing 1 to that many),
                 each a ticket of the shared shape that meets the ticket
                 standard, none larger than the repository's limit, none
                 wider than what the ticket may touch, none about money, a
                 secret, a sign-in, legal terms, a purchase or the kill
                 switch; a duplicate only of a ticket the tick offered; the
                 caps per tick and per day; at most `split.max_depth` splits
                 deep before a person sees it. Anything else: the ticket
                 starts whole (before the first start) or goes to a person
                 (after the reviews), with the reason.

What is decided is written to the `Split <yyyy-mm>` ledger first (act.py
`size`), one comment per key, the first counting, and everything after it
follows from that line, so a tick that dies at any step is finished by the
next one: the parts go to the ghost tickets' intake as a request line in the
Reviews ledger (`source=split`), where they take the normal lanes (they may
start by themselves where policy.yml says a ghost's ticket may, they may be
queued, or wait for the lead, the coordinator or the owner; never straight
to a start), the parent is told in plain words, and later closed when every
part is done. A ticket that is a tracker item's copy is split in the tracker
instead: its parts are that item's sub-items, in order (agentlib/sizeplan.py,
GS-909), and no GitHub issue is filed for them.

Standard library only.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timedelta

from . import globs, markers, policy as policies, preflight, prompts, ticketshape, ticketstyle, triage

__all__ = ["concrete", "TITLE", "BODY", "MONTHS", "CHECK", "NARROW", "PLAN", "OUTCOMES", "VERDICTS", "SOURCE", "key", "parse_key", "comment", "lines",
           "parse_answer", "parse_plan", "plan_words", "judge", "engine_key", "entry", "parent_words", "measure", "trial_of", "TRIAL_VERDICTS",
           "AFTER_RUN_RULE", "record_files", "area_parts", "area_answer", "after_run"]

TITLE = "Split"
BODY = ("The size check's decisions (docs/how-it-works.md, \"The size check\"), one comment per ticket checked, written by the tick before "
        "anything else happens. Written by the tick only. Do not edit.")
MONTHS = 2
CHECK, NARROW, LARGE = "size", "narrow", "large"
# A big ticket's plan: its own key beside the check's, so the
# plan's line (started with its plan, or without it and why) is kept apart.
PLAN = "plan"
# What the ledger records: started as it is; split into smaller tickets
# before it started; not started, the same outcome as another ticket;
# narrowed after the reviews (the wide one closed); a person's; big enough
# to plan first, so its first start waits for its plan.
# The readiness check (2026-12-12): one question must be answered first, or
# it should not start at all. Both hold the ticket for the lead (VECTOR's
# unstick class `cannot_pass`: it narrows the text with the answer, or drops it).
OUTCOMES = ("whole", "split", "duplicate", "narrow", "person", "big", "question", "not_needed")
READINESS_HOLDS = ("question", "not_needed")
# The rule on the line of a first reading that asked a question: nobody is told yet, a second reading decides (sizeplan
# `whole_reading`). An older engine reads the line as the hold it was before.
ASKED_ONCE = "ready.asked-once"
# What the lead may send: its reading, or `unknown` when the model's answer
# could not be read. `big` (before the first start only): one outcome, but
# big enough that its first start waits for a plan and a definition of done.
VERDICTS = ("whole", "split", "duplicate", "cannot", "big", "question", "not_needed", "unknown")
READ_BY = ("local", "frontier")    # who gave the reading the lead handed on (lead/sizing.py)
PLAN_PROVENANCE = "lead_plan"     # the lead's plan of a big ticket (policy.parse_request)
PLAN_KIND = "plan"
PLAN_WAIT_MINUTES = 60            # a big ticket waits this long for its plan, from the check's line; then the lead is told, and it still waits
PLAN_LIMITS = {"plan": (40, 4000), "done_when": (20, 400)}
PLAN_KEYS = frozenset({"plan", "done_when", "review"})
SOURCE = "split"                  # the ghost tickets' request line the parts go in (ghosttickets.SOURCES)
PROVENANCE = "lead_size"          # the lead's request (policy.parse_request)
REQUEST_KIND = "size"
CANDIDATE_DAYS = 14               # closed tickets looked at for the same outcome
MAX_CANDIDATES = 5
MAX_SIMILAR = 5
# The ticket's text the check reads, after the title. It was 1,200 until 2026-12-26, and the feed cut it at 1,200 once more,
# through the words that said it was cut: of 1,712 tickets of two weeks 1,538 were read in part, and of 223 held for a
# question 27 were asked for the rest of their text. The longest of the 1,712 has 10,694 characters, so none is cut now. The
# model takes far more; the bound is the feed's own room (feed.MIRROR_FEED_BYTES), for sizeplan.MAX_QUEUE tickets at once.
MAX_TEXT = 12_000
OLD_TEXT = 1200                   # what a reading from before 2026-12-26 had of it
# The parts a text that is still too long keeps beside its beginning: what the check asks for when it can't see it.
KEPT_PARTS = re.compile(r"(?:evidence|what to do|done when|acceptance)\b", re.I)
_HEADING = re.compile(r"^(?:#{1,6} +|(?:- +)?\*\*)(?P<name>[^\n*:]{1,80})", re.M)
LEFT_OUT = "[The system left out {n} characters of this ticket here. They stand in the ticket itself, so this gap is never a reason to ask.]"
MAX_FINDINGS = 5
MAX_FINDING = 200
MAX_REASON = 300
MAX_ANSWERED_CHILDREN = 6         # the lead forwards at most this many, with the count it saw
CHILD_KINDS = ("fix", "test", "docs", "chore", "research", "feature")
_NAME = r"[A-Za-z0-9._-]{1,100}"
_KEY = re.compile(rf"(size|narrow|large|plan|elsewhere)/({_NAME})/([0-9]{{1,9}})/([0-9]{{8}}T[0-9]{{6}}Z)")
_RULE = re.compile(r"^[a-z0-9._-]{1,60}$")
_LINE = re.compile(rf"\A<!-- agent-split key=(\S{{1,160}}) outcome=(whole|split|duplicate|narrow|person|big|question|not_needed) rule=([a-z0-9._-]{{1,60}}) depth=([0-9]{{1,2}}) "
                   r"request=([0-9a-f]{32}) run=([0-9]{1,15}) -->\n```json\n([^\n]{2,40000})\n```")
# How much of the ticket's text a reading had, on a line of its own after the block, where every reader of the line before
# 2026-12-26 stops: a line without it is from before, when a reading had OLD_TEXT at most.
_READ = re.compile(r"\n<!-- agent-split-read ([0-9]{1,7}) of ([0-9]{1,7}) -->")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EDIT_SLACK_SECONDS = 2
NO_REQUEST = "0" * 32
MAX_BLOCK = 40_000                # a line's data, as it is written: a longer one would not be read back (_LINE)
# The person-facing text of a part, as the model may write it (the rest is
# the system's words).
CHILD_LIMITS = {"title": (8, 70), "what": (20, 400), "why": (20, 500), "done": (10, 400)}
CHILD_KEYS = frozenset({"title", "what", "why", "done", "size", "paths", "kind", "after"})
ANSWER_KEYS = frozenset({"verdict", "reason", "duplicate_of", "children", "count"})
# The plan-review trial (docs/how-it-works.md, "The plan-review
# trial"): a second model's verdict on the lead's reading, carried with the
# answer and kept on the Split line, for the retro to measure. It changes no
# decision.
TRIAL_KEYS = frozenset({"model", "verdict", "reason"})
TRIAL_VERDICTS = ("agree", "disagree")
_TRIAL_MODEL = re.compile(r"[A-Za-z0-9._:/-]{1,80}")
_BLOCK_KEYS = frozenset({"reason", "children", "of", "dont", "count", "title"})


def trial_of(raw) -> dict | None:
    """A trial reviewer's verdict, strict: exactly {model, verdict, reason};
    None for anything else (the decision never depends on it)."""
    if not isinstance(raw, dict) or set(raw) != TRIAL_KEYS or not isinstance(raw["model"], str) or not _TRIAL_MODEL.fullmatch(raw["model"]):
        return None
    if raw["verdict"] not in TRIAL_VERDICTS:
        return None
    reason = _line_text(raw["reason"], MAX_REASON) if isinstance(raw["reason"], str) else ""
    return {"model": raw["model"], "verdict": raw["verdict"], "reason": reason} if reason else None


# --------------------------------------------------------------- keys

def key(kind: str, repo: str, issue: int, epoch: str) -> str:
    """The key of one check: what is checked (`size` before the first start,
    `narrow` after the reviews, `large` after a run too large for one
    change, `plan` a big ticket's plan), of which ticket, for which
    labelling."""
    made = f"{kind}/{repo}/{int(issue)}/{epoch}"
    if not _KEY.fullmatch(made):
        raise ValueError("bad size check key")
    return made


def parse_key(made: str) -> dict | None:
    match = _KEY.fullmatch(made or "")
    if not match:
        return None
    return {"kind": match.group(1), "repo": match.group(2), "issue": int(match.group(3)), "epoch": match.group(4)}


# ------------------------------------------------------------- the ledger

def _escaped(data) -> str:
    # ASCII, with every character that could close the comment or make
    # markup written as an escape (as ghosttickets._escaped).
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def _line_text(text, limit: int) -> str:
    text = _CONTROL.sub(" ", str(text or ""))
    return " ".join(re.sub(r"[`<>@]", "", text).split())[:limit]


def block(reason: str, children=(), of: int = 0, dont=(), count: int = 0, title: str = "", trial: dict | None = None) -> dict:
    """What a line keeps beside its outcome: the reason in one line, the
    parts (each a ticket of the shared shape, as filed), the ticket it
    duplicates, what the reviews objected to, how many parts the answer
    had, and the checked ticket's title (for the parent's words and the
    retro); and the plan-review trial's verdict, when there was one."""
    data = {"reason": _line_text(reason, MAX_REASON), "children": [dict(child) for child in children], "of": int(of),
            "dont": [_line_text(line, MAX_FINDING) for line in dont][:MAX_FINDINGS], "count": int(count), "title": _line_text(title, 120)}
    trial = trial_of(trial)
    if trial is not None:
        data["trial"] = trial
    return data


def fits(data: dict) -> bool:
    """Whether a line with this data can be read back."""
    return len(_escaped(data)) <= MAX_BLOCK


def comment(made: str, outcome: str, rule: str, depth: int, request_id: str, run: int, data: dict, note: str, read=None) -> str:
    """One whole line of the Split ledger. `read`: (characters of the ticket's text the reading had, of how many)."""
    if (not _KEY.fullmatch(made or "") or outcome not in OUTCOMES or not _RULE.match(rule or "") or not 0 <= int(depth) <= 9
            or not re.fullmatch(r"[0-9a-f]{32}", request_id or "") or set(data) - {"trial"} != _BLOCK_KEYS
            or ("trial" in data and trial_of(data["trial"]) is None)):
        raise ValueError("bad Split ledger line")
    return (f"<!-- agent-split key={made} outcome={outcome} rule={rule} depth={int(depth)} request={request_id} run={int(run)} -->\n"
            f"```json\n{_escaped(data)}\n```" + (f"\n<!-- agent-split-read {int(read[0])} of {int(read[1])} -->" if read else "")
            + f"\n{prompts.one_line(note, 300)}")


def _block(text: str) -> dict | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) - {"trial"} != _BLOCK_KEYS or ("trial" in data and trial_of(data["trial"]) is None):
        return None
    if (not isinstance(data["reason"], str) or not isinstance(data["children"], list) or not all(isinstance(c, dict) for c in data["children"])
            or isinstance(data["of"], bool) or not isinstance(data["of"], int) or not isinstance(data["dont"], list)
            or not all(isinstance(d, str) for d in data["dont"]) or isinstance(data["count"], bool) or not isinstance(data["count"], int)
            or not isinstance(data["title"], str)):
        return None
    children = []
    for child in data["children"]:
        made, _why, _notes = ticketshape.check({k: v for k, v in child.items() if k != "after"})
        if made is None:
            return None
        children.append({**made, "after": child.get("after") is True})
    return {**data, "children": children}


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def lines(comments: list, author: str) -> list:
    """Every well-formed line written by `author` and never edited, oldest
    first, each key once (the first; of a run's hand-overs on one start the
    last, while the one before it only left the ticket with the lead): {key,
    kind, repo, issue, epoch, outcome, rule, depth, request, run, at, block,
    read}. `read`: (characters of the ticket's text the reading had, of how
    many), None on a line from before 2026-12-26. Whether the run that wrote a
    line checks out is the caller's to ask."""
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        text = str(entry.get("body") or "").replace("\r\n", "\n")
        match = _LINE.match(text)
        if not match:
            continue
        read = _READ.match(text, match.end())
        parsed = parse_key(match.group(1))
        data = _block(match.group(7))
        if parsed is None or data is None:
            continue
        try:
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"key": match.group(1), **parsed, "outcome": match.group(2), "rule": match.group(3), "depth": int(match.group(4)),
                    "request": match.group(5), "run": int(match.group(6)), "at": at, "block": data,
                    "read": (int(read.group(1)), int(read.group(2))) if read else None})
    out.sort(key=lambda line: line["at"])
    kept: dict = {}
    for line in out:
        first = kept.get(line["key"])
        if first is None:
            kept[line["key"]] = line
        elif line["kind"] == "elsewhere" and first["outcome"] == "person":
            del kept[line["key"]]              # and at its own time, so the oldest stays first
            kept[line["key"]] = line
    return list(kept.values())


# ---------------------------------------------------------- the answer

def _text(value, low: int, high: int) -> str | None:
    if not isinstance(value, str) or _CONTROL.search(value):
        return None
    value = " ".join(value.split())
    return value if low <= len(value) <= high else None


def parse_answer(body) -> dict | None:
    """The lead's answer as the tick reads it (the request's body), strict:
    one JSON object with exactly {verdict, reason, duplicate_of, children,
    count}, each of its kind, and optionally the plan-review trial's
    `trial`; every part with exactly {title, what, why, done, size, paths,
    kind, after}. None for anything else: a ticket whose check could not be
    read starts whole, and one after its reviews goes to a person, as
    before. A `trial` that is not of its shape is dropped, never the
    answer: the trial changes no decision."""
    if not isinstance(body, str) or len(body) > 8000:
        return None
    try:
        data = json.loads(body, object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) - {"trial", "by"} != ANSWER_KEYS or data["verdict"] not in VERDICTS[:-1]:
        return None
    if "by" in data and data["by"] not in READ_BY:
        return None
    reason = _text(data["reason"], 1, MAX_REASON)
    of, count, rows = data["duplicate_of"], data["count"], data["children"]
    if reason is None or isinstance(of, bool) or not isinstance(of, int) or of < 0 or isinstance(count, bool) or not isinstance(count, int):
        return None
    if not isinstance(rows, list) or len(rows) > MAX_ANSWERED_CHILDREN or count < len(rows) or count > 100:
        return None
    if (data["verdict"] == "duplicate") != bool(of) or (data["verdict"] != "split" and (rows or count)):
        return None
    children = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != CHILD_KEYS:
            return None
        texts = {name: _text(row[name], *CHILD_LIMITS[name]) for name in CHILD_LIMITS}
        size, paths = row["size"], row["paths"]
        if (any(value is None for value in texts.values()) or isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= policies.MAX_SIZE
                or not isinstance(paths, list) or len(paths) > 10 or not all(policies.path_ok(p) for p in paths) or len(set(paths)) != len(paths)
                or row["kind"] not in CHILD_KINDS or not isinstance(row["after"], bool)):
            return None
        children.append({**texts, "size": size, "paths": list(paths), "kind": row["kind"], "after": row["after"]})
    return {"verdict": data["verdict"], "reason": reason, "duplicate_of": of, "children": children, "count": count, "trial": trial_of(data.get("trial")),
            "by": data.get("by") or "local"}


def parse_plan(body) -> dict | None:
    """A big ticket's plan as the tick reads it (a `plan` request's body), strict: one JSON object with exactly {plan, done_when,
    review}: the plan in plain words (40 to 4000 characters, lines kept),
    its definition of done in one line (20 to 400), and the second model's
    review of it (`trial_of`'s shape, {model, verdict, reason}) or null
    when the reviewer did not answer. None for anything else: the ticket
    then keeps waiting for a plan, and its hold says why."""
    if not isinstance(body, str) or len(body) > 8000:
        return None
    try:
        data = json.loads(body, object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != PLAN_KEYS:
        return None
    plan = data["plan"]
    if not isinstance(plan, str) or _CONTROL.search(plan):
        return None
    plan = "\n".join(line.rstrip() for line in plan.strip().splitlines())
    done = _text(data["done_when"], *PLAN_LIMITS["done_when"])
    if not PLAN_LIMITS["plan"][0] <= len(plan) <= PLAN_LIMITS["plan"][1] or done is None:
        return None
    review = data["review"]
    if review is not None:
        review = trial_of(review)
        if review is None:
            return None
    return {"plan": plan, "done_when": done, "review": review}


def plan_words(plan: dict) -> str:
    """The comment a big ticket gets when it starts with its plan: the plan,
    its definition of done and the review, as the system's record of what
    the first start was given. The plan and the review's reason are a
    model's words: quoted, each line cut, never markup."""
    quoted = "\n".join("> " + _line_text(line, 400) if line.strip() else ">" for line in plan["plan"].splitlines()[:60])
    review = plan.get("review")
    said = (f"Reviewed by {review['model']}: it {'agrees' if review['verdict'] == 'agree' else 'disagrees'} ({_line_text(review['reason'], MAX_REASON).rstrip('.')})."
            if review else "Not reviewed: the second model gave no review in the shape asked for.")
    return ("Plan receipt. The size check found this big enough to plan first, so its first start waited for a plan and a definition of done.\n\n"
            f"{quoted}\n\nDone when: {_line_text(plan['done_when'], 400)}\n\n{said}")


def _pairs(items):
    out = {}
    for name, value in items:
        if name in out:
            raise ValueError("duplicate key")
        out[name] = value
    return out


def _within(path: str, scope) -> bool:
    """Is a part's declared path inside what the ticket may touch? The path
    itself, and the path with every wildcard read as a plain name, must
    match one of the ticket's own globs."""
    probe = "/".join(re.sub(r"\*+|\?", "x", part) for part in path.split("/"))
    return any(globs.match(pattern, path) and globs.match(pattern, probe) for pattern in scope) or path in scope


def _size_words(size: int) -> str:
    return "Small" if size <= 100 else "Medium" if size <= 400 else "Large"


# How a part's document names the files it makes (splitparts.py shows it to its writer).
NEW_FILES = "New files this part adds (the default branch does not have them yet): "
_MAKES = r"\b(?:add|creat|writ|introduc|mak|build)(?:s|e|es|ing)?\b(?:\s+(?!(?:to|in|into|of|for|from|on|at|with|by)\b)[\w'-]+){0,4}\s+[`\"']?"


def _names(text: str, path: str) -> bool:
    """Does a text name this file, by its path or by its own name?"""
    return any(re.search(rf"(?<![A-Za-z0-9_./-]){re.escape(name)}(?![A-Za-z0-9_/-])(?!\.[A-Za-z0-9])", str(text or "")) for name in {path, path.rsplit("/", 1)[-1]})


def _says_it_makes(raw: dict, path: str) -> bool:
    """Do a part's own words say it makes this file ("adds a new `x.py`")?
    Naming a file it adds something to is not that."""
    text = " ".join(str(raw[key]) for key in ("title", "what", "done"))
    names = "(?:" + "|".join(re.escape(name) for name in (path, path.rsplit("/", 1)[-1])) + r")(?![A-Za-z0-9_/-])(?!\.[A-Za-z0-9])"
    return bool(re.search(_MAKES + names, text, re.I) or re.search(r"\bnew\s+(?:[\w'-]+,?\s+){0,3}[`\"']?" + names, text, re.I))


def with_new_files(children: list, on_default, tree, ticket: str = "", run_files=()) -> list:
    """The parts with every file the default branch lacks settled (ticket 7559:
    8 of 14 tickets whose run was too large went to a person because their cut
    named a file it was to make). Such a file stays, in `new`, when the
    ticket's own refused run made it (`run_files`, its record), or when its
    folder is there and the part says it makes it or the ticket names it: that
    part makes it anew. A later part may name it too, and then waits for that one
    (`after`, on every part between). A name with its folders left out stands
    for the one file it can be (`preflight.resolve`). Anything else is taken
    out, into `gone`, and the part says so. Nothing is settled where the file
    list was not read (`tree` empty)."""
    out, maker = [], {}
    for n, raw in enumerate(children, 1):
        kept, new, gone = [], [], []
        for path in raw["paths"]:
            if tree and on_default is not None and concrete(path) and on_default(path) is False:
                folder = path.rpartition("/")[0]
                there = any(held.startswith(folder + "/") for held in tree) if folder else True
                if path in maker:
                    for between in out[maker[path]:]:
                        between["after"] = True
                    raw = {**raw, "after": True}
                elif path in run_files:
                    new.append(path)
                elif found := preflight.resolve(path, tree) if not folder or not there else "":
                    path = found
                elif there and (_names(ticket, path) or _says_it_makes(raw, path)):
                    new.append(path)
                else:
                    gone.append(path)
                    continue
            if path not in kept:
                kept.append(path)
        maker.update(dict.fromkeys(new, n))
        out.append({**raw, "paths": kept, "new": new, "gone": gone})
    return out


def _child(raw: dict, n: int, total: int, *, repo: str, issue: int, parent_title: str, kind: str, dont: list, siblings: list,
           too_large: bool = False) -> dict:
    """One part as a ticket of the shared shape: the model's title, what,
    why, done-when, size and paths, and the system's own words for the
    rest (what yes and no lead to, the size and risk, where it starts, what
    it leaves to the other parts)."""
    ref = f"{repo}#{int(issue)}"
    after = raw["after"] and n > 1
    narrow = bool(dont) and not too_large
    others = [title for m, title in enumerate(siblings, 1) if m != n]
    start = (f"A narrower part of {ref} ({prompts.one_line(parent_title, 80)}), which the reviewer sent back." if narrow
             else f"Part {n} of {total} of {ref} ({prompts.one_line(parent_title, 80)}), which was too large for one change." if too_large
             else f"Part {n} of {total} of {ref} ({prompts.one_line(parent_title, 80)}).")
    if after:
        start += f" Start it after part {n - 1} has landed: it builds on it."
    if raw.get("new"):
        start += f" {NEW_FILES}{', '.join(raw['new'])}."
    scope = ("Do not repeat what the reviewer objected to: " + " ".join(f"{line.rstrip('.')}." for line in dont)) if narrow else ""
    if raw.get("gone"):
        scope = (f"The size check also named {', '.join(raw['gone'])}, which the default branch does not have: do not look for it, and do not make it. "
                 + scope).strip()
    if others:
        scope = (scope + " " if scope else "") + "Left to the other parts: " + "; ".join(prompts.one_line(t, 70) for t in others) + "."
    item = {
        "title": raw["title"], "what": raw["what"], "why": raw["why"], "acceptance": raw["done"], "kind": kind, "repo": repo, "size": raw["size"],
        "evidence": [ref], "paths": list(raw["paths"]),
        "if_accepted": (f"A ghost does this part on its own, after part {n - 1} has landed." if after else "A ghost does this part on its own, "
                        "with its own check that it is done."),
        "if_declined": f"This part stays undone, so the larger ticket it came from ({ref}) stays open.",
        "risk": f"{_size_words(raw['size'])}: about {raw['size']} lines. It gets the usual checks and review.",
        "start": start[:1500],
    }
    if scope:
        item["not_in_scope"] = scope[:500]
    return item


def judge(answer: dict | None, *, check: str, repo: str, issue: int, title: str, kind: str, paths, depth: int, split, max_lines: int,
          policy, candidates, dont=(), reviewed: bool = False, on_default=None, tree=(), ticket: str = "", run_files=()) -> tuple:
    """(outcome, rule, parts, reason, of) for one answer, by code.

    `check` is CHECK (before the first start) or NARROW (after the reviews);
    `kind` and `paths` what the ticket was filed as ('' and () for a
    person's own ticket: then a part takes the kind the answer gives it, of
    a short list, and any paths); `depth` how many splits deep the ticket
    already is; `split` policy.yml's `split:`; `max_lines` the largest
    change the repository takes (business.yml `max_changed_lines`);
    `candidates` the ticket numbers offered as possible duplicates; `dont`
    what the reviews objected to (a narrowing). `on_default(path)`: whether
    the repository's default branch holds that file (True, False, or None
    for not known): a part built on a file it does not hold is refused
    (rule 3 of the stopped tickets, 1 Dec 2026: echomancer#10 and #11 were
    split against a file that only an attempt the reviewer turned down had
    made). One the part is to make is no such file, and a wrong name among
    right ones is only taken out (`with_new_files`, from `tree`, the default
    branch's files, `ticket`, its text, and `run_files`, what its refused run
    changed): a part is refused when none of its files is left. A glob or a
    directory is never checked: a part may add files there."""
    fallback = "whole" if check == CHECK else "person"
    prefix = {CHECK: "split", NARROW: "narrow", LARGE: "large"}[check]
    if answer is None:
        return fallback, f"{prefix}.unreadable", [], "The size check's answer could not be read.", 0
    reason = answer["reason"]
    verdict = answer["verdict"]
    if verdict == "whole":
        return fallback, f"{prefix}.whole" if check == CHECK else f"{prefix}.cannot", [], reason, 0
    if verdict == "cannot":
        return fallback, f"{prefix}.cannot", [], reason, 0
    if verdict == "big":
        # One outcome, but big enough to plan first: before the
        # first start only, and never a person's kind of ticket (that one
        # starts as the person filed it).
        if check != CHECK:
            return fallback, f"{prefix}.cannot", [], reason, 0
        if kind and (kind in policy.never_kinds or kind in policy.ask_kinds):
            return fallback, f"{prefix}.kind", [], reason, 0
        return "big", "split.big", [], reason, 0
    if verdict in READINESS_HOLDS:
        # The readiness check (before the first start only): one question to
        # answer first, or not to start at all. Never a person's kind of
        # ticket, which starts as the person filed it.
        if check != CHECK:
            return fallback, f"{prefix}.cannot", [], reason, 0
        if kind and (kind in policy.never_kinds or kind in policy.ask_kinds):
            return fallback, f"{prefix}.kind", [], reason, 0
        return verdict, "ready." + verdict.replace("_", "-"), [], reason, 0
    if verdict == "duplicate":
        if check == CHECK and answer["duplicate_of"] in candidates:
            return "duplicate", "duplicate.model", [], reason, answer["duplicate_of"]
        return fallback, f"{prefix}.not-a-candidate", [], reason, 0
    children, count = answer["children"], answer["count"]
    least = 1 if check == NARROW else 2
    if count > split.max_children:
        return fallback, f"{prefix}.too-many", [], f"It came back in {count} parts; at most {split.max_children} are taken.", 0
    if count < least or len(children) != count:
        return fallback, f"{prefix}.too-few", [], reason, 0
    if depth >= split.max_depth:
        return "person", f"{prefix}.depth", [], f"It was split {depth} times already; a person decides the next cut.", 0
    if kind and (kind in policy.never_kinds or (policy.triage is not None and kind in triage._owner_kinds(policy)) or kind in policy.ask_kinds):
        return fallback, f"{prefix}.kind", [], f"A {kind} ticket is split only by a person.", 0
    siblings = [child["title"] for child in children]
    made_before: set = set()
    parts, children = [], with_new_files(children, on_default, tree, ticket, run_files)
    for n, raw in enumerate(children, 1):
        if raw["size"] > max_lines:
            return fallback, f"{prefix}.too-large", [], f"Part {n} would change about {raw['size']} lines, more than {max_lines}.", 0
        if paths and not all(_within(path, paths) for path in raw["paths"]):
            return fallback, f"{prefix}.wider", [], f"Part {n} would touch files the ticket may not.", 0
        missing = [path for path in raw["paths"] if path not in raw["new"] and path not in made_before
                   and on_default is not None and concrete(path) and on_default(path) is False]
        made_before.update(raw["new"])
        missing = missing or (raw["gone"] if not raw["paths"] else [])
        if missing:
            return fallback, f"{prefix}.not-on-default", [], f"Part {n} names {missing[0]}, which is not on the default branch.", 0
        part_kind = kind or raw["kind"]
        item = _child(raw, n, count, repo=repo, issue=issue, parent_title=title, kind=part_kind, dont=list(dont), siblings=siblings,
                      too_large=check == LARGE)
        if part_kind in policy.never_kinds or triage.reserved(item["title"], item["what"], item["why"], item["acceptance"]):
            return fallback, f"{prefix}.reserved", [], f"Part {n} is about something only the owner decides.", 0
        made, why, _notes = ticketshape.check(item)
        if made is None:
            return fallback, f"{prefix}.shape", [], f"Part {n} is not a ticket: {why}.", 0
        below = ticketstyle.check(made)
        if below:
            return fallback, f"{prefix}.style", [], f"Part {n} falls short of the ticket standard: {below[0]}.", 0
        parts.append({**made, "after": bool(raw["after"]) and n > 1})
    outcome = "narrow" if check == NARROW else "split"
    return outcome, prefix, parts, reason, 0


# ------------------------------------------------- a run too large, by code

# A too-large run's own record says how many lines each file took (work.py
# `size_breakdown`, from the verify job's `size_files`). When nobody can read
# it with a model (the lead is away, or its answer could not be read or did
# not cut it), code cuts it by file area instead: one part per
# area, in 2 to AREA_PARTS ordered parts, each waiting on the one before.
AFTER_RUN_RULE = "split.after-run"
AREA_PARTS = 4
_ROW_NUMBER = re.compile(r"^[0-9][0-9,]{0,14}$")


def record_files(record: str) -> list[tuple[str, int]] | None:
    """The counted files of a too-large record's "Lines per file" table,
    as [(path, lines)] in the table's order; None when the table is missing,
    unreadable, or does not name every file ("and N more file(s)")."""
    rows = []
    for line in preflight.size_table(record).splitlines()[1:]:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2 or all(set(cell) <= set("-: ") for cell in cells) or {c.lower() for c in cells} >= {"lines", "file"}:
            continue
        numbers = [n for n, cell in enumerate(cells) if _ROW_NUMBER.fullmatch(cell)]
        if not numbers:
            return None
        path = next((cell.strip("`").strip() for n, cell in enumerate(cells) if n != numbers[0]), "")
        if not path or any(c.isspace() for c in path):
            return None
        rows.append((path, int(cells[numbers[0]].replace(",", ""))))
    return rows or None


def _area(path: str, stems: dict) -> str:
    """A file's area: its folder; a test goes with the code it tests (a file
    of the change whose name it carries), so a part is never code without
    its test."""
    folder, _, name = path.rpartition("/")
    stem = name.rsplit(".", 1)[0]
    if name.startswith("test_") or stem.endswith("_test") or "/tests/" in f"/{folder}/":
        subject = stem.removeprefix("test_").removesuffix("_test")
        if subject in stems:
            return stems[subject]
    return folder


def area_parts(files: list[tuple[str, int]], max_lines: int, most: int = AREA_PARTS) -> list[dict] | None:
    """The record's files cut by area into 2 to `most` parts, each within
    `max_lines`: [{"area", "paths", "lines"}], largest area first. Areas are
    merged, smallest pair first, only while there are more than `most`.
    None when it cannot be cut so (one area alone is over the limit, or
    everything is one area)."""
    stems = {path.rpartition("/")[2].rsplit(".", 1)[0]: path.rpartition("/")[0] for path, _n in files
             if not path.rpartition("/")[2].startswith("test_") and "/tests/" not in f"/{path.rpartition('/')[0]}/"}
    areas: dict[str, dict] = {}
    for path, count in files:
        area = _area(path, stems)
        slot = areas.setdefault(area, {"area": area, "paths": [], "lines": 0})
        slot["paths"].append(path)
        slot["lines"] += count
    parts = sorted(areas.values(), key=lambda a: (-a["lines"], a["area"]))
    while len(parts) > most:
        a, b = parts[-2], parts[-1]
        if a["lines"] + b["lines"] > max_lines:
            return None
        merged = {"area": f"{a['area']} and {b['area']}", "paths": a["paths"] + b["paths"], "lines": a["lines"] + b["lines"]}
        parts = sorted(parts[:-2] + [merged], key=lambda x: (-x["lines"], x["area"]))
    if len(parts) < 2 or any(p["lines"] > max_lines for p in parts):
        return None
    return parts


def area_answer(record: str, title: str, max_lines: int, most: int = AREA_PARTS) -> dict | None:
    """The size check's answer for a too-large run, written by code from
    its record (as `parse_answer` would give it), for `judge` to hold to
    every rule a model's answer is held to; None when it cannot be cut by
    area. Each part names its files, takes the lines they took, and waits
    on the part before it."""
    files = record_files(record)
    parts = area_parts(files, max_lines, most) if files else None
    if parts is None:
        return None
    total, count, short = sum(p["lines"] for p in parts), len(parts), prompts.one_line(title, 40).rstrip(".")
    ordinals = ("first", "second", "third", "fourth", "fifth", "sixth")
    children = []
    for n, part in enumerate(parts, 1):
        children.append({
            "title": f"{short}, part {n} of {count}",
            "what": (f"The {ordinals[n - 1]} of {count} parts of a change that was too large to review at once: the files of one area of the "
                     f"code, about {part['lines']:,} of its {total:,} changed lines, made again on their own."),
            "why": (f"The whole change was refused for its size, so none of it could land. In {count} parts, each small enough to review, "
                    "the work moves on without a person cutting it by hand."),
            "done": "The files this part names are changed as the larger ticket asks, with their tests passing, and the change is merged.",
            "size": part["lines"], "paths": list(part["paths"]), "kind": "feature", "after": n > 1})
    return {"verdict": "split", "reason": f"Cut by code into {count} parts by file area, from the run's own lines per file ({total:,} lines).",
            "duplicate_of": 0, "children": children, "count": count}


def after_run(record: str, *, repo: str, issue: int, title: str, kind: str, paths, depth: int, split, max_lines: int, policy,
              on_default=None) -> tuple:
    """`judge` on the code's own cut of a too-large run (`area_answer`), as
    (outcome, rule, parts, reason, of); a split's rule is AFTER_RUN_RULE.
    A part's files the default branch does not hold yet (the run made them)
    are named by their folder, so the rule against a part built on a file
    only a refused attempt made still holds for every file it names."""
    answer = area_answer(record, title, max_lines, min(AREA_PARTS, split.max_children))
    if answer is None:
        return "person", "large.no-areas", [], "It could not be cut by file area: one area alone is over the limit, or it is all one area.", 0
    for child in answer["children"]:
        kept = []
        for path in child["paths"]:
            held = on_default(path) if on_default is not None else None
            named = path if held is not False else (path.rpartition("/")[0] + "/*" if "/" in path else "*")
            if named not in kept:
                kept.append(named)
        child["paths"] = kept
    outcome, rule, parts, reason, of = judge(answer, check=LARGE, repo=repo, issue=issue, title=title, kind=kind, paths=paths, depth=depth,
                                             split=split, max_lines=max_lines, policy=policy, candidates=set(), on_default=on_default)
    return outcome, AFTER_RUN_RULE if outcome == "split" else rule, parts, reason, of


def concrete(path: str) -> bool:
    """A file path, not a glob and not a directory."""
    return isinstance(path, str) and not any(c in path for c in "*?[") and not path.endswith("/") and "." in path.rsplit("/", 1)[-1]


# ------------------------------------------------------ the same outcome

_KEY_LINE = re.compile(r"^(?:For the system: key |Key: )(\S{3,200})\s*$", re.M)


def engine_key(body) -> str:
    """The system's own key of a ticket it filed (its last line,
    `For the system: key ...`, or `Key: ...` as it was written before), or ''."""
    found = _KEY_LINE.findall(str(body or "").replace("\r\n", "\n"))
    return found[-1] if found else ""


# -------------------------------------------------------------- the feed

def shown(body, most: int = MAX_TEXT) -> tuple[str, int]:
    """(a ticket's text for a reading of at most `most` characters, how many
    of its characters are left out). Whole when it fits. Else its beginning,
    then a line that says how much is missing, then the parts a reader would
    ask for (`KEPT_PARTS`), each cut to its share."""
    text = str(body or "")
    if len(text) <= most:
        return text, 0
    heads = list(_HEADING.finditer(text))
    parts = [(head.start(), heads[n + 1].start() if n + 1 < len(heads) else len(text)) for n, head in enumerate(heads) if KEPT_PARTS.match(head["name"].strip())]
    room = most - len(LEFT_OUT) - 40
    share = room // 2 // max(1, len(parts))
    start = room - sum(min(share, end - at) + 2 for at, end in parts)
    kept = [text[max(at, start):min(end, at + share)] for at, end in parts if min(end, at + share) > start]
    left = len(text) - start - sum(map(len, kept))
    return "\n\n".join([text[:start], LEFT_OUT.format(n=left), *kept]), left


def entry(made: str, repo: str, issue: int, title: str, body: str, *, depth: int, max_children: int, limits: dict, declared: dict,
          similar=(), candidates=(), findings=(), high_risk: bool = False) -> dict:
    """One ticket for the lead to check (the status feed's `size_check`):
    plain data, each text cut to its size; the feed cleans it again."""
    text = str(body or "")
    return {"key": made, "kind": made.split("/", 1)[0], "repo": repo, "issue": int(issue), "title": prompts.one_line(title, 200),
            "text": shown(text)[0], "depth": int(depth), "max_children": int(max_children), "limits": dict(limits),
            "declared": dict(declared), "similar": list(similar)[:MAX_SIMILAR], "candidates": list(candidates)[:MAX_CANDIDATES],
            "findings": [prompts.one_line(f, MAX_FINDING) for f in findings][:MAX_FINDINGS], "high_risk": bool(high_risk)}


# --------------------------------------------------------- what people read

def parent_words(outcome: str, reason: str, parts=(), of: int = 0, of_state: str = "", ready_label: str = "", rounds: int = 0,
                 tracker_ref: str = "") -> str:
    """The comment on the checked ticket, in the ticket standard's words
    (docs/ticket-style.md, "Comments on tickets": what happened and what's
    next). `tracker_ref`: the tracker item the ticket is a copy of, whose
    sub-items a split's parts are (GS-909)."""
    reason = _line_text(reason, MAX_REASON).rstrip(".") or "no reason given"
    titles = "\n".join(f"{n}. {prompts.one_line(part['title'], 80)}" + (" (after the one before it)" if part.get("after") else "")
                       for n, part in enumerate(parts, 1))
    if outcome == "split" and tracker_ref:
        return (f"Not started: the size check found this is more than one ghost can finish in one attempt ({reason}). "
                f"It is split into {len(parts)} smaller items, filed in the tracker as sub-items of {tracker_ref}, each waiting on the one before it, "
                f"done in this order:\n\n{titles}\n\nEach goes through the usual lanes. {tracker_ref} and this copy close when they are all done. "
                f"To start it whole after all, put `{ready_label}` back on.")
    if outcome == "split":
        return (f"Not started: the size check found this is more than one ghost can finish in one attempt ({reason}). "
                f"It is split into {len(parts)} smaller tickets, filed under this one and done in this order:\n\n{titles}\n\n"
                f"Each goes through the usual lanes. This one closes when they are all done. To start it whole after all, put `{ready_label}` back on.")
    if outcome == "narrow":
        return (f"The reviewer sent this back {rounds} times, so it was narrowed instead of marked stuck ({reason}). "
                f"What it does next is filed as {len(parts)} narrower ticket{'s' if len(parts) != 1 else ''}, each told what the reviewer "
                f"objected to:\n\n{titles}\n\nThis one is closed as split.")
    if outcome == "big":
        return (f"Held for a plan: the size check found this is one outcome, but big enough to plan first ({reason}). "
                "Its first start waits for a plan, a definition of done and a recorded review, written and reviewed by the lead's models; "
                "it does not start without all three.")
    if outcome == "question":
        asked = reason if reason.endswith("?") else reason + "."
        return (f"Not started: before a ghost can do this, one question needs an answer: {asked} VECTOR answers it by narrowing this "
                f"ticket's text (or closes it), and the narrowed ticket starts by itself. To start it as it is, put `{ready_label}` back on.")
    if outcome == "not_needed":
        return (f"Not started: the readiness check found it may not be needed ({reason}). VECTOR closes it or narrows it to what is still "
                f"needed. To start it as it is, put `{ready_label}` back on.")
    if outcome == "duplicate":
        where = f"#{int(of)}" + (f" ({of_state})" if of_state else "")
        return (f"Not started: it asks for the same outcome as {where} ({reason}). When that one lands, this one closes with it; if that one closes "
                f"without being done, or nothing will start it, this one starts by itself. If it is different after all, put `{ready_label}` back on "
                "and it starts as it is.")
    return reason + "."


# ----------------------------------------------------------- the retro

def measure(split_lines: list, ghost_lines: list, run_entries: list, review_entries: list, repos: dict, now: datetime, days: int = 14,
            stuck_label: str = "agent-stuck") -> dict:
    """How the size check did over the last `days` days (the retro, docs/
    schedules.md "The retro"): tickets checked, split before the first
    start, found the same as another, narrowed after their reviews, sent to
    a person; and how the parts ended, each by its own record: merged on
    the first try (one start, no reviewer sent it back, its pull request
    merged), sent back (a reviewer asked for changes), stuck (labelled
    stuck now), or still going."""
    since = now - timedelta(days=days)
    # A plan's own line is not a check: its ticket's check line counts it once. Nor a first question: the second reading's line does.
    recent = [line for line in split_lines if isinstance(line.get("at"), datetime) and line["at"] >= since and line.get("kind") != PLAN
              and line.get("rule") != ASKED_ONCE]
    outcomes = Counter(line["outcome"] for line in recent)
    rules = Counter(line["rule"] for line in recent if line["outcome"] in ("whole", "person") and line["rule"] not in ("split.whole",))
    parts = [line for line in ghost_lines if "/split/" in line["key"] and line["outcome"] != "never" and isinstance(line.get("at"), datetime)
             and line["at"] >= since]
    starts = Counter((e["repo"], e["issue"]) for e in run_entries if e.get("kind") == "start")
    sent_back = {(getattr(e, "repo", ""), getattr(e, "issue", 0)) for e in review_entries
                 if getattr(e, "verdict", "") == "request_changes" and getattr(e, "error", "") != "checks"}
    merged, stuck = set(), set()
    for name, data in (repos or {}).items():
        for pull in data.get("agent_pull_request_details") or []:
            number = markers.issue_from_branch(str(pull.get("head") or ""))
            if number and pull.get("merged_at"):
                merged.add((name, number))
        for item in data.get("open_issues") or []:
            if stuck_label in (item.get("labels") or []):
                stuck.add((name, item.get("number")))
    def end(where) -> str:
        if not where[1]:
            return "proposed"
        if where in stuck:
            return "stuck"
        if where in sent_back:
            return "sent_back"
        if where in merged:
            return "merged_first_try" if starts.get(where, 0) <= 1 else "merged_later"
        return "going"
    ended = Counter(end((line["repo"], line["issue"])) for line in parts)
    # The plan-review trial: how what the trial reviewer agreed
    # with, and what it did not, ended: a split by its parts, anything else
    # by the ticket itself; set against the gate's own verdicts (sent back)
    # and the merges.
    parts_of: dict = {}
    for line in parts:
        origin = line.get("origin")
        if isinstance(origin, tuple) and len(origin) == 2:
            parts_of.setdefault(origin, []).append((line["repo"], line["issue"]))
    trial = {verdict: Counter() for verdict in TRIAL_VERDICTS}
    models = Counter()
    for line in recent:
        verdict = (line["block"].get("trial") or {}).get("verdict")
        if verdict not in trial:
            continue
        models[line["block"]["trial"]["model"]] += 1
        trial[verdict]["read"] += 1
        for where in (parts_of.get((line["repo"], line["issue"])) or [] if line["outcome"] in ("split", "narrow") else [(line["repo"], line["issue"])]):
            trial[verdict][end(where)] += 1
    return {
        "window": {"since": since.strftime("%Y-%m-%d"), "until": now.strftime("%Y-%m-%d"), "days": days},
        "checked": len([line for line in recent if line["kind"] == CHECK]), "whole": outcomes.get("whole", 0),
        "split_before_start": outcomes.get("split", 0), "duplicates": outcomes.get("duplicate", 0),
        "narrowed_after_reviews": outcomes.get("narrow", 0), "to_a_person": outcomes.get("person", 0),
        "held_for_a_question": outcomes.get("question", 0), "held_not_needed": outcomes.get("not_needed", 0),
        "not_taken": [{"rule": rule, "count": count} for rule, count in rules.most_common(3)],
        "parts": len(parts), "parts_ended": {k: ended.get(k, 0) for k in ("merged_first_try", "merged_later", "sent_back", "stuck", "going", "proposed")},
        "trial": {"models": sorted(models), **{verdict: {k: trial[verdict].get(k, 0) for k in ("read", "merged_first_try", "merged_later", "sent_back",
                                                                                               "stuck", "going", "proposed")}
                                               for verdict in TRIAL_VERDICTS}} if models else None,
    }
