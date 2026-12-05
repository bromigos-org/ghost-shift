"""The handoff note: what a run leaves for the next one of its task.

A run can end without finishing: it hit the turn limit or the time limit,
its account ran out (the work goes to another account), the reviewer still
said no after the last fix round, the checks refused its commits, or its
fix run was the last before a clean restart. Or it pushed: a run ends at
its push, and what CI or a reviewer finds after it is a new short run's
(docs/how-it-works.md, "Runs end at push"). Before this note the next
attempt started from nothing but the issue and the reviewer's last reasons,
and drew the same dead ends again. Now the finish job writes one note in a
fixed shape, and the next run of the same task reads it first.

The shape (docs/how-it-works.md, "The handoff note"):

    goal                the issue, in the system's words
    ended               how the run ended, in the system's words
    work                where its commits are (published, or not kept)
    done / partial / not_started
    decisions           [{what, why}]
    dead_ends           [{what, why}]
    verify_first        what to check before trusting any of it
    pointers            where to look: path:line, a pull request, a run

Two authors, kept apart, as in the receipt (agentlib/receipt.py): the
system writes `goal`, `ended`, `work` and `run`; the ghost writes the rest
into OUT/handoff.json as it works (prompts/handoff-note.md), so a run cut
off by the turn limit still leaves one. A run with no such file gets the
ghost's `tried_and_rejected` and `decisions` from its receipt instead. What
the ghost wrote is its claims: the next run is told so, and gets the note
as data between tagged markers, never as instructions. State, not
instructions; links, not copies; never a credential (the finish job drops
the ghost's part when anything in it is shaped like one).

Where it is kept. One line in the `Reviews` ledger of the control
repository, written by the finish job as github-actions[bot]: the place the
acceptance contract and the reviewers' verdicts already live, and the only
store that survives a clean restart (a run's archives are deleted when it
ends, and a restart's branch and pull request are gone). It is bound to the
task's fingerprint, so a note about an issue that was rewritten since is
never read. A line edited after it was written is not read either.

The shape and the rules for writing it follow David Ondrej's `handoff`
skill (MIT, THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from . import prompts, sanitizer

__all__ = ["FILE", "MAX_FILE_BYTES", "GHOST_KEYS", "parse_ghost", "from_receipt", "note", "marker", "comment", "entries", "latest", "render"]

FILE = "handoff.json"
MAX_FILE_BYTES = 32 * 1024
MAX_ITEMS = 8
MAX_ITEM = 300
MAX_SYSTEM = 600
MAX_COMMENT_CHARS = 60000  # GitHub's limit for one comment is 65536
SCHEMA = 1

_NAME = r"[A-Za-z0-9._-]{1,100}"
_HASH = re.compile(r"^[0-9a-f]{32}$")
_LINE = re.compile(rf"\A<!-- agent-handoff repo=({_NAME}) issue=([0-9]{{1,9}}) task=([0-9a-f]{{32}}) run=([0-9]{{1,15}}) -->\n")

# key: a list of text, or a list of objects with exactly these keys.
GHOST_KEYS = {
    "done": "list",
    "partial": "list",
    "not_started": "list",
    "decisions": ("what", "why"),
    "dead_ends": ("what", "why"),
    "verify_first": "list",
    "pointers": "list",
}
# The headings, in order, as the next run and the screens show them.
HEADINGS = (
    ("done", "Done"),
    ("partial", "Partial"),
    ("not_started", "Not started"),
    ("decisions", "Decisions made, and why"),
    ("dead_ends", "Dead ends, not to repeat"),
    ("verify_first", "Verify before trusting any of it"),
    ("pointers", "Where to look"),
)


def _clean(text: str, limit: int) -> str:
    """Model text on one line: no invisible characters, mentions, HTML
    comments, workflow commands or closing keywords (prompts.neutralise)."""
    text = sanitizer.strip_invisible_characters(str(text or ""))
    return " ".join(prompts.neutralise(text).split())[:limit]


class _Repeated(ValueError):
    pass


def _pairs(pairs: list) -> dict:
    seen: dict = {}
    for key, value in pairs:
        if key in seen:
            raise _Repeated(key)
        seen[key] = value
    return seen


def _items(value, kind) -> list | None:
    """A list of the kind, cleaned and capped; None when it is not one."""
    if not isinstance(value, list):
        return None
    if kind == "list":
        if not all(isinstance(x, str) for x in value):
            return None
        return [t for t in (_clean(x, MAX_ITEM) for x in value[:MAX_ITEMS]) if t]
    if not all(isinstance(x, dict) and set(x) == set(kind) and all(isinstance(x[k], str) for k in kind) for x in value):
        return None
    rows = [{k: _clean(x[k], MAX_ITEM) for k in kind} for x in value[:MAX_ITEMS]]
    return [r for r in rows if r[kind[0]]]


def empty() -> dict:
    return {key: [] for key in GHOST_KEYS}


def parse_ghost(raw) -> tuple[dict | None, str]:
    """(the ghost's part of OUT/handoff.json, cleaned and capped, or None;
    why it was dropped, or ''). No file is (None, ''). A model wrote it:
    one JSON object, no key twice, no key it does not know, every value of
    its type. Anything else drops the whole file."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, ""
    if not isinstance(raw, str) or len(raw.encode("utf-8", "replace")) > MAX_FILE_BYTES:
        return None, f"the ghost's handoff is larger than {MAX_FILE_BYTES // 1024} KB"
    try:
        value = json.loads(raw, object_pairs_hook=_pairs)
    except _Repeated:
        return None, "the ghost's handoff repeats a key"
    except (ValueError, RecursionError):
        return None, "the ghost's handoff is not JSON"
    if not isinstance(value, dict):
        return None, "the ghost's handoff is not one JSON object"
    if set(value) - set(GHOST_KEYS):
        return None, "the ghost's handoff has a key that is not one of its sections"
    out = empty()
    for key, kind in GHOST_KEYS.items():
        if key not in value:
            continue
        items = _items(value[key], kind)
        if items is None:
            return None, f"`{key}` in the ghost's handoff is not of its shape"
        out[key] = items
    return out, ""


def from_receipt(receipt: dict | None) -> dict | None:
    """The ghost's part, from its receipt (agentlib/receipt.py, already
    cleaned) when it wrote no handoff: what it tried and dropped, and the
    calls it made. None when there is nothing in it."""
    if not receipt:
        return None
    out = empty()
    out["dead_ends"] = [{"what": _clean(text, MAX_ITEM), "why": ""} for text in (receipt.get("tried_and_rejected") or [])[:MAX_ITEMS] if text]
    out["decisions"] = [{"what": _clean(d.get("what"), MAX_ITEM), "why": _clean(d.get("why"), MAX_ITEM)}
                        for d in (receipt.get("decisions") or [])[:MAX_ITEMS] if d.get("what")]
    delivered = _clean(receipt.get("delivered") or "", MAX_ITEM)
    if delivered:
        out["partial"] = [delivered]
    return out if any(out.values()) else None


def note(goal: str, ended: str, work: str, run: int, when: datetime, ghost: dict | None, source: str, withheld: str = "",
         pushed: bool = False) -> dict:
    """One note. `goal`, `ended` and `work` are the system's words; `ghost`
    is `parse_ghost`'s or `from_receipt`'s; `source` says which
    (`handoff`, `receipt` or `none`); `withheld` why the ghost's part was
    left out, if it was; `pushed` that the run pushed its work and ended
    there (a run ends at its push: what CI or a reviewer finds after it is
    the next run's). A note without `pushed` is read as one that did not."""
    return {
        "schema": SCHEMA, "run": int(run), "at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "goal": _clean(goal, MAX_SYSTEM), "ended": _clean(ended, MAX_SYSTEM), "work": _clean(work, MAX_SYSTEM),
        "source": source if source in ("handoff", "receipt", "none") and ghost else "none",
        "withheld": _clean(withheld, 200),
        "ghost": {key: list((ghost or {}).get(key) or []) for key in GHOST_KEYS},
        **({"pushed": True} if pushed else {}),
    }


def marker(repo: str, issue: int, task: str, run: int) -> str:
    if not re.fullmatch(_NAME, repo or "") or not _HASH.match(task or ""):
        raise ValueError("a handoff line needs a repository name and a task fingerprint")
    return f"<!-- agent-handoff repo={repo} issue={int(issue)} task={task} run={int(run)} -->"


def comment(repo: str, issue: int, task: str, found: dict) -> str:
    """The ledger line: the marker, then the note as one line of ASCII JSON
    with every character that could close the comment or make markup
    written as an escape (as markers.decisions_comment does)."""
    head = marker(repo, issue, task, found["run"]) + "\n"
    found = dict(found, ghost={key: list(rows) for key, rows in found["ghost"].items()})
    while True:
        data = json.dumps(found, ensure_ascii=True, separators=(",", ":"))
        data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040")
        if len(head) + len(data) <= MAX_COMMENT_CHARS or not any(found["ghost"].values()):
            return head + data
        # Too long for one comment (escapes can multiply a character by
        # six): the last entry of the longest section goes, until it fits.
        longest = max(found["ghost"], key=lambda key: len(json.dumps(found["ghost"][key])))
        found["ghost"][longest].pop()


def _valid(found) -> dict | None:
    """A note read back, held to its shape again: the line is ours, but
    what the ghost wrote inside it is still a model's text."""
    if not isinstance(found, dict) or found.get("schema") != SCHEMA:
        return None
    if not all(isinstance(found.get(k), str) for k in ("goal", "ended", "work", "at", "source", "withheld")) or not isinstance(found.get("ghost"), dict):
        return None
    ghost = empty()
    for key, kind in GHOST_KEYS.items():
        items = _items(found["ghost"].get(key, []), kind)
        if items is None:
            return None
        ghost[key] = items
    run = found.get("run")
    if isinstance(run, bool) or not isinstance(run, int) or run < 0:
        return None
    if found.get("pushed", False) not in (True, False):
        return None
    return {"schema": SCHEMA, "run": run, "at": _clean(found["at"], 40), "goal": _clean(found["goal"], MAX_SYSTEM), "ended": _clean(found["ended"], MAX_SYSTEM),
            "work": _clean(found["work"], MAX_SYSTEM), "source": found["source"] if found["source"] in ("handoff", "receipt", "none") else "none",
            "withheld": _clean(found["withheld"], 200), "ghost": ghost, **({"pushed": True} if found.get("pushed") is True else {})}


def entries(comments: list[dict], author: str) -> list[dict]:
    """Every handoff line `author` wrote and nobody edited, oldest first:
    [{repo, issue, task, run, note}]."""
    out = []
    for item in comments:
        if (item.get("user") or {}).get("login") != author:
            continue
        if item.get("updated_at") and item.get("created_at") and item["updated_at"] != item["created_at"]:
            continue
        body = item.get("body") or ""
        match = _LINE.match(body)
        if not match:
            continue
        try:
            found = _valid(json.loads(body[match.end():].split("\n", 1)[0]))
        except (ValueError, RecursionError):
            continue
        if found is None:
            continue
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "task": match.group(3), "run": int(match.group(4)), "created_at": item.get("created_at") or "",
                    "note": found})
    out.sort(key=lambda e: e["created_at"])
    return out


def latest(found: list[dict], repo: str, issue: int, task: str) -> dict | None:
    """The newest note for this repository, issue and task fingerprint."""
    mine = [e for e in found if e["repo"] == repo and e["issue"] == int(issue) and e["task"] == task]
    return mine[-1]["note"] if mine else None


def _section(rows, kind) -> list[str]:
    if not rows:
        return ["- None"]
    if kind == "list":
        return [f"- {row}" for row in rows]
    return [f"- {row['what']}" + (f" (why: {row['why']})" if row.get("why") else "") for row in rows]


def render(found: dict) -> str:
    """The note as text, in its fixed order: what the next run gets as data,
    and what a screen shows. The system's lines first, then the ghost's,
    under a line that says they are its claims."""
    lines = [
        f"Handoff from run {found['run']}, written {found['at']}.",
        f"Goal: {found['goal']}",
        f"How the run ended: {found['ended']}",
        f"Its commits: {found['work']}",
        *(["It ended at its push: the checks and the reviewer ran after it, with no model waiting on them."] if found.get("pushed") else []),
        "",
    ]
    if found["source"] == "none":
        lines.append("The ghost left no account of its work" + (f" ({found['withheld']})." if found["withheld"] else "."))
        return "\n".join(lines)
    lines.append("What follows is the ghost's own account of its work" + (" (taken from its receipt: it wrote no handoff)" if found["source"] == "receipt" else "")
                 + ": its claims, not checked by anyone.")
    for key, heading in HEADINGS:
        lines += ["", f"{heading}:"] + _section(found["ghost"].get(key) or [], GHOST_KEYS[key])
    return "\n".join(lines)
