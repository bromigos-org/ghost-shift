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
part is done.

Standard library only.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timedelta

from . import globs, markers, policy as policies, prompts, ticketshape, ticketstyle, triage

__all__ = ["concrete", "TITLE", "BODY", "MONTHS", "CHECK", "NARROW", "OUTCOMES", "VERDICTS", "SOURCE", "key", "parse_key", "comment", "lines", "parse_answer",
           "judge", "engine_key", "entry", "parent_words", "measure", "trial_of", "TRIAL_VERDICTS"]

TITLE = "Split"
BODY = ("The size check's decisions (docs/how-it-works.md, \"The size check\"), one comment per ticket checked, written by the tick before "
        "anything else happens. Written by the tick only. Do not edit.")
MONTHS = 2
CHECK, NARROW, LARGE = "size", "narrow", "large"
# What the ledger records: started as it is; split into smaller tickets
# before it started; not started, the same outcome as another ticket;
# narrowed after the reviews (the wide one closed); a person's.
OUTCOMES = ("whole", "split", "duplicate", "narrow", "person")
# What the lead may send: its reading, or `unknown` when the model's answer
# could not be read.
VERDICTS = ("whole", "split", "duplicate", "cannot", "unknown")
SOURCE = "split"                  # the ghost tickets' request line the parts go in (ghosttickets.SOURCES)
PROVENANCE = "lead_size"          # the lead's request (policy.parse_request)
REQUEST_KIND = "size"
CANDIDATE_DAYS = 14               # closed tickets looked at for the same outcome
MAX_CANDIDATES = 5
MAX_SIMILAR = 5
MAX_TEXT = 1200                   # the ticket's text the check reads, after the title
MAX_FINDINGS = 5
MAX_FINDING = 200
MAX_REASON = 300
MAX_ANSWERED_CHILDREN = 6         # the lead forwards at most this many, with the count it saw
CHILD_KINDS = ("fix", "test", "docs", "chore", "research", "feature")
_NAME = r"[A-Za-z0-9._-]{1,100}"
_KEY = re.compile(rf"(size|narrow|large)/({_NAME})/([0-9]{{1,9}})/([0-9]{{8}}T[0-9]{{6}}Z)")
_RULE = re.compile(r"^[a-z0-9._-]{1,60}$")
_LINE = re.compile(rf"\A<!-- agent-split key=(\S{{1,160}}) outcome=(whole|split|duplicate|narrow|person) rule=([a-z0-9._-]{{1,60}}) depth=([0-9]{{1,2}}) "
                   r"request=([0-9a-f]{32}) run=([0-9]{1,15}) -->\n```json\n([^\n]{2,40000})\n```")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EDIT_SLACK_SECONDS = 2
NO_REQUEST = "0" * 32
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
    change), of which ticket, for which labelling."""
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


def comment(made: str, outcome: str, rule: str, depth: int, request_id: str, run: int, data: dict, note: str) -> str:
    """One whole line of the Split ledger."""
    if (not _KEY.fullmatch(made or "") or outcome not in OUTCOMES or not _RULE.match(rule or "") or not 0 <= int(depth) <= 9
            or not re.fullmatch(r"[0-9a-f]{32}", request_id or "") or set(data) - {"trial"} != _BLOCK_KEYS
            or ("trial" in data and trial_of(data["trial"]) is None)):
        raise ValueError("bad Split ledger line")
    return (f"<!-- agent-split key={made} outcome={outcome} rule={rule} depth={int(depth)} request={request_id} run={int(run)} -->\n"
            f"```json\n{_escaped(data)}\n```\n{prompts.one_line(note, 300)}")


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
    first, each key once (the first): {key, kind, repo, issue, epoch,
    outcome, rule, depth, request, run, at, block}. Whether the run that
    wrote a line checks out is the caller's to ask."""
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        parsed = parse_key(match.group(1))
        data = _block(match.group(7))
        if parsed is None or data is None:
            continue
        try:
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"key": match.group(1), **parsed, "outcome": match.group(2), "rule": match.group(3), "depth": int(match.group(4)),
                    "request": match.group(5), "run": int(match.group(6)), "at": at, "block": data})
    out.sort(key=lambda line: line["at"])
    kept, seen = [], set()
    for line in out:
        if line["key"] not in seen:
            seen.add(line["key"])
            kept.append(line)
    return kept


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
    if not isinstance(data, dict) or set(data) - {"trial"} != ANSWER_KEYS or data["verdict"] not in VERDICTS[:4]:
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
    return {"verdict": data["verdict"], "reason": reason, "duplicate_of": of, "children": children, "count": count, "trial": trial_of(data.get("trial"))}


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
    scope = ("Do not repeat what the reviewer objected to: " + " ".join(f"{line.rstrip('.')}." for line in dont)) if narrow else ""
    if others:
        scope = (scope + " " if scope else "") + "Left to the other parts: " + "; ".join(prompts.one_line(t, 70) for t in others) + "."
    item = {
        "title": raw["title"], "what": raw["what"], "why": raw["why"], "acceptance": raw["done"], "kind": kind, "repo": repo, "size": raw["size"],
        "evidence": [ref], "paths": list(raw["paths"]),
        "if_accepted": (f"A ghost does this part on its own, after part {n - 1} has landed." if after else "A ghost does this part on its own, "
                        "with its own check that it is done."),
        "if_declined": f"This part stays undone, so the larger ticket it came from ({ref}) stays open.",
        "risk": f"{_size_words(raw['size'])}: about {raw['size']} lines. It gets the usual checks and review.",
        "start": start[:500],
    }
    if scope:
        item["not_in_scope"] = scope[:500]
    return item


def judge(answer: dict | None, *, check: str, repo: str, issue: int, title: str, kind: str, paths, depth: int, split, max_lines: int,
          policy, candidates, dont=(), reviewed: bool = False, on_default=None) -> tuple:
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
    for not known): a part that names a file it does not hold is refused
    (rule 3 of the stopped tickets, 1 Dec 2026: echomancer#10 and #11 were
    split against a file that only an attempt the reviewer turned down had
    made). A glob or a directory is never checked: a part may add files there."""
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
    parts = []
    for n, raw in enumerate(children, 1):
        if raw["size"] > max_lines:
            return fallback, f"{prefix}.too-large", [], f"Part {n} would change about {raw['size']} lines, more than {max_lines}.", 0
        if paths and not all(_within(path, paths) for path in raw["paths"]):
            return fallback, f"{prefix}.wider", [], f"Part {n} would touch files the ticket may not.", 0
        missing = [path for path in raw["paths"] if on_default is not None and concrete(path) and on_default(path) is False]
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

def entry(made: str, repo: str, issue: int, title: str, body: str, *, depth: int, max_children: int, limits: dict, declared: dict,
          similar=(), candidates=(), findings=(), high_risk: bool = False) -> dict:
    """One ticket for the lead to check (the status feed's `size_check`):
    plain data, each text cut to its size; the feed cleans it again."""
    text = str(body or "")
    return {"key": made, "kind": made.split("/", 1)[0], "repo": repo, "issue": int(issue), "title": prompts.one_line(title, 200),
            "text": prompts.clip(text, MAX_TEXT), "depth": int(depth), "max_children": int(max_children), "limits": dict(limits),
            "declared": dict(declared), "similar": list(similar)[:MAX_SIMILAR], "candidates": list(candidates)[:MAX_CANDIDATES],
            "findings": [prompts.one_line(f, MAX_FINDING) for f in findings][:MAX_FINDINGS], "high_risk": bool(high_risk)}


# --------------------------------------------------------- what people read

def parent_words(outcome: str, reason: str, parts=(), of: int = 0, of_state: str = "", ready_label: str = "", rounds: int = 0) -> str:
    """The comment on the checked ticket, in the ticket standard's words
    (docs/ticket-style.md, "Comments on tickets": what happened and what's
    next)."""
    reason = _line_text(reason, MAX_REASON).rstrip(".") or "no reason given"
    titles = "\n".join(f"{n}. {prompts.one_line(part['title'], 80)}" + (" (after the one before it)" if part.get("after") else "")
                       for n, part in enumerate(parts, 1))
    if outcome == "split":
        return (f"Not started: the size check found this is more than one ghost can finish in one attempt ({reason}). "
                f"It is split into {len(parts)} smaller tickets, filed under this one and done in this order:\n\n{titles}\n\n"
                f"Each goes through the usual lanes. This one closes when they are all done. To start it whole after all, put `{ready_label}` back on.")
    if outcome == "narrow":
        return (f"The reviewer sent this back {rounds} times, so it was narrowed instead of marked stuck ({reason}). "
                f"What it does next is filed as {len(parts)} narrower ticket{'s' if len(parts) != 1 else ''}, each told what the reviewer "
                f"objected to:\n\n{titles}\n\nThis one is closed as split.")
    if outcome == "duplicate":
        where = f"#{int(of)}" + (f" ({of_state})" if of_state else "")
        return (f"Not started: it asks for the same outcome as {where} ({reason}). If it is different after all, put `{ready_label}` back on "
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
    recent = [line for line in split_lines if isinstance(line.get("at"), datetime) and line["at"] >= since]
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
        "not_taken": [{"rule": rule, "count": count} for rule, count in rules.most_common(3)],
        "parts": len(parts), "parts_ended": {k: ended.get(k, 0) for k in ("merged_first_try", "merged_later", "sent_back", "stuck", "going", "proposed")},
        "trial": {"models": sorted(models), **{verdict: {k: trial[verdict].get(k, 0) for k in ("read", "merged_first_try", "merged_later", "sent_back",
                                                                                               "stuck", "going", "proposed")}
                                               for verdict in TRIAL_VERDICTS}} if models else None,
    }
