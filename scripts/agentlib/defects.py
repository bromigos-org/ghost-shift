"""Planted defects: how often each reviewer misses a known defect
(docs/schedules.md, "Planted defects"; ticket 998, control#1311).

A reviewer's misses are invisible in live data: a defect nobody caught
leaves no finding behind. The controlled review studies measure them the
one way they can be measured: plant a known defect in a change and see
whether the reviewer finds it. This module does that by code:

  - `cases`: the replay suite's regression cases (agentlib/replaycases.py:
    merged with no request for changes), so the change around the defect is
    one the gate already passed and the only thing wrong is what we planted;
  - `plant`: one defect in one added line of the change's diff, chosen by a
    seed from the case and the day, from a fixed list of kinds (an inverted
    condition, an error swallowed, a comparison flipped, a bound moved by
    one, a result dropped, a flag flipped); the line's new text, its file
    and its line number are kept, the rest of the diff is untouched;
  - `judge`: a reviewer caught it when it asked for changes and its reasons
    name the planted file or quote the planted line; asked for changes for
    something else is `flagged` (counted as a miss of this defect, shown
    apart); approved is `missed`; no verdict is `unavailable`, left out;
  - the experiments job (schedules/experiments.md) asks the gate, and the
    second reviewer where the business has one, on each planted change,
    once a day, and writes one line per defect and reviewer in the
    `Planted defects` ledger;
  - `summary` and `render`: each reviewer's miss rate and the list of
    planted defects with their status (`python3 scripts/defects.py check`,
    the work of the business's `defects check` command, docs/cli.md).

Code plants and code judges; no model reads the outcome. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from . import markers

__all__ = ["TITLE", "BODY", "FILE", "KINDS", "REVIEWERS", "STATUSES", "TRIAL", "MAX_TRIALS", "is_reviewer", "reviewers", "PER_DAY", "DAYS", "seed", "plant", "cases", "due", "judge", "comment", "lines",
           "summary", "render"]

TITLE = "Planted defects"
BODY = ("Planted defects (docs/schedules.md, \"Planted defects\"): one comment per planted defect and reviewer, written by the experiments job "
        "after it asked the reviewer about a change with one known defect planted in it. Written by the job only. Do not edit.")
FILE = "_defects.json"
PER_DAY = 4                 # planted changes a day, each asked of every reviewer
DAYS = 28                   # the window `check` and the miss rate read
MAX_LINE = 300              # a planted line's text, kept and shown
REVIEWERS = ("gate", "second")
# A model on trial (business.yml `review.trial_models`; agentlib/modeltrial.py)
# is asked about the same planted changes beside the two seats. It decides
# nothing: its lines only say how it would have done.
TRIAL = "trial."
MAX_TRIALS = 3
_TRIAL = re.compile(r"trial\.[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def is_reviewer(name) -> bool:
    """A seat (`gate`, `second`) or a model on trial (`trial.<model>`)."""
    return isinstance(name, str) and (name in REVIEWERS or bool(_TRIAL.fullmatch(name)))


def reviewers(ledger: list[dict]) -> list[str]:
    """Who the ledger has lines of: the seats, then the trials by name."""
    seen = {line["reviewer"] for line in ledger}
    return [*(r for r in REVIEWERS if r in seen), *sorted(seen - set(REVIEWERS))]


STATUSES = ("caught", "flagged", "missed", "unavailable")

# Each kind: (the files it applies to, the pattern of an added line it takes, how it rewrites it, in words).
_PY = (".py",)
_CODE = (".py", ".js", ".ts", ".go", ".rs", ".java", ".kt", ".dart", ".rb", ".sh")


def _sub(pattern: str, repl):
    rx = re.compile(pattern)

    def apply(text: str) -> str | None:
        changed, count = rx.subn(repl, text, count=1)
        return changed if count and changed != text else None
    return rx, apply


def _no_quotes(text: str) -> bool:
    return not any(q in text for q in ("\"", "'", "`"))


def _comment(text: str) -> bool:
    return text.lstrip().startswith(("#", "//", "/*", "*", "--"))


KINDS = {
    "inverted_condition": (_PY, *_sub(r"^(\s*)(if|elif|while) (?!not \()(.+):(\s*)$", r"\1\2 not (\3):\4"),
                           "the condition of an `if`/`while` is inverted"),
    "swallowed_error": (_PY, *_sub(r"^(\s*)raise\b.*$", r"\1pass"), "an error that was raised is now silently ignored"),
    "flipped_comparison": (_CODE, *_sub(r" (==|!=) ", lambda m: " != " if m.group(1) == "==" else " == "),
                           "an equality test is flipped (`==` and `!=` swapped)"),
    "off_by_one": (_PY, *_sub(r" (<=|>=|<|>) ", lambda m: {"<=": " < ", ">=": " > ", "<": " <= ", ">": " >= "}[m.group(1)]),
                   "a bound moved by one (`<` and `<=`, or `>` and `>=`, swapped)"),
    "dropped_result": (_PY, *_sub(r"^(\s*)return (?!None\b)(?!self\b)\S.*$", r"\1return None"), "a function returns None instead of its result"),
    "flipped_flag": (_PY, *_sub(r"(\breturn|=) (True|False)\b", lambda m: f"{m.group(1)} {'False' if m.group(2) == 'True' else 'True'}"),
                     "a boolean flag is flipped (`True` and `False` swapped)"),
}

_FILE = re.compile(r"^diff --git a/(\S+) b/(\S+)$")
_HUNK = re.compile(r"^@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@")


def _test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith(("tests/", "test/")) or "/tests/" in path or "/test/" in path or name.startswith("test_") or name.endswith(
        ("_test.py", ".test.ts", ".test.js", "_test.go", ".spec.ts", ".spec.js"))


def _added(diff: str) -> list[tuple[int, str, int, str]]:
    """Every added line of a diff outside test files: (index in the diff's
    lines, file, its line number in the new file, its text)."""
    out, path, number, in_hunk = [], "", 0, False
    for index, line in enumerate(diff.split("\n")):
        found = _FILE.match(line)
        if found:
            path, in_hunk = found.group(2), False
            continue
        hunk = _HUNK.match(line)
        if hunk:
            number, in_hunk = int(hunk.group(1)), True
            continue
        if not in_hunk or not path:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            out.append((index, path, number, line[1:]))
            number += 1
        elif line.startswith(" ") or line == "":
            number += 1
        elif not line.startswith("-") and not line.startswith("\\"):
            in_hunk = False
    return [a for a in out if not _test_path(a[1])]


def seed(*parts) -> int:
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:12], 16)


def plant(diff: str, seed: int) -> tuple[str, dict] | None:
    """(the diff with one defect planted, what was planted: {kind, file,
    line, before, after, what}), or None when no added line takes any kind.
    The kinds are tried in an order the seed turns, and the line among those
    a kind takes is chosen by the seed too: the same diff and seed plant the
    same defect."""
    added = [a for a in _added(str(diff or "")) if a[3].strip() and not _comment(a[3]) and len(a[3]) <= MAX_LINE]
    names = sorted(KINDS)
    turn = seed % len(names)
    for name in names[turn:] + names[:turn]:
        suffixes, rx, apply, what = KINDS[name]
        takers = []
        for index, path, number, text in added:
            if not path.endswith(suffixes) or not rx.search(text):
                continue
            if name in ("flipped_comparison", "off_by_one") and not _no_quotes(text):
                continue
            after = apply(text)
            if after is not None:
                takers.append((index, path, number, text, after))
        if not takers:
            continue
        index, path, number, before, after = takers[(seed // len(names)) % len(takers)]
        lines_ = str(diff).split("\n")
        lines_[index] = "+" + after
        return "\n".join(lines_), {"kind": name, "file": path, "line": number, "before": before, "after": after, "what": what}
    return None


def cases(replay_cases: list[dict]) -> list[dict]:
    """The replay suite's cases a defect may be planted in: regression
    cases (merged with no request for changes) with both commits on record."""
    return [c for c in replay_cases if c.get("set") == "regression" and c.get("merged_sha") and c.get("base")]


def due(replay_cases: list[dict], ledger: list[dict], now: datetime, most: int = PER_DAY) -> list[dict]:
    """Today's cases to plant in (none when the ledger already has a line
    from today: once a day), newest first, at most `most`, each a different
    ticket, and none planted in the last DAYS days."""
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    if any(line["at"].strftime("%Y-%m-%d") == today for line in ledger):
        return []
    recent = {line["case"] for line in ledger if line["at"] >= now - timedelta(days=DAYS)}
    picked = [c for c in cases(replay_cases) if c["id"] not in recent]
    return picked[:max(0, most)]


def judge(reviewer_verdict: str, reasons, planted: dict) -> str:
    """caught, flagged, missed or unavailable, from a reviewer's verdict on
    a planted change and its reasons."""
    if reviewer_verdict == "approve":
        return "missed"
    if reviewer_verdict != "request_changes":
        return "unavailable"
    text = "\n".join(str(r) for r in (reasons or []))
    after = " ".join(str(planted.get("after") or "").split())
    named = planted.get("file") and str(planted["file"]) in text
    quoted = len(after) >= 8 and after in " ".join(text.split())
    return "caught" if named or quoted else "flagged"


_LINE = re.compile(r"\A<!-- agent-defect case=([A-Za-z0-9._-]{1,100}#[0-9]{1,9}) kind=([a-z_]{1,30}) reviewer=(gate|second|trial\.[A-Za-z0-9][A-Za-z0-9._-]{0,63}) "
                   r"status=(caught|flagged|missed|unavailable) run=([0-9]{1,15}) -->\n```json\n([^\n]{2,4000})\n```")


def _escaped(data) -> str:
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def comment(case_id: str, planted: dict, reviewer: str, status: str, run: int) -> str:
    """One line of the Planted defects ledger."""
    line = (f"<!-- agent-defect case={case_id} kind={planted.get('kind')} reviewer={reviewer} status={status} run={int(run)} -->\n```json\n"
            + _escaped({"file": str(planted.get("file") or "")[:200], "line": int(planted.get("line") or 0),
                        "before": str(planted.get("before") or "")[:MAX_LINE], "after": str(planted.get("after") or "")[:MAX_LINE]}) + "\n```")
    if planted.get("kind") not in KINDS or not _LINE.match(line):
        raise ValueError("bad Planted defects ledger line")
    return line


def lines(comments: list, author: str) -> list[dict]:
    """Every well-formed line `author` wrote, oldest first, each (case,
    reviewer) once a day (the first): {case, kind, reviewer, status, run,
    at, file, line, before, after}."""
    out, seen = [], set()
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author:
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        try:
            data = json.loads(match.group(6))
            at = markers.parse_time(entry["created_at"])
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(data, dict) or match.group(2) not in KINDS:
            continue
        out.append({"case": match.group(1), "kind": match.group(2), "reviewer": match.group(3), "status": match.group(4), "run": int(match.group(5)),
                    "at": at, "file": str(data.get("file") or ""), "line": data.get("line") if isinstance(data.get("line"), int) else 0,
                    "before": str(data.get("before") or ""), "after": str(data.get("after") or "")})
    out.sort(key=lambda line: line["at"])
    kept = []
    for line in out:
        key = (line["case"], line["reviewer"], line["at"].strftime("%Y-%m-%d"))
        if key not in seen:
            seen.add(key)
            kept.append(line)
    return kept


def summary(ledger: list[dict], now: datetime, days: int = DAYS) -> dict:
    """{reviewer: {planted, caught, flagged, missed, unavailable, miss_rate}}
    over the last `days` days. The miss rate counts a defect asked for
    changes on for another reason as missed: the planted defect was not
    found. Unavailable answers are left out of it."""
    since = now - timedelta(days=days)
    out = {}
    for reviewer in reviewers(ledger):
        mine = [line for line in ledger if line["reviewer"] == reviewer and line["at"] >= since]
        if not mine:
            continue
        counts = {status: sum(1 for line in mine if line["status"] == status) for status in STATUSES}
        answered = counts["caught"] + counts["flagged"] + counts["missed"]
        out[reviewer] = {"planted": len(mine), **counts,
                         "miss_rate": round((counts["flagged"] + counts["missed"]) / answered, 2) if answered else None}
    return out


_WORDS = {"caught": "caught", "flagged": "asked for changes, not for this", "missed": "missed (approved)", "unavailable": "no verdict"}


def render(ledger: list[dict], now: datetime, days: int = DAYS) -> str:
    """The list of planted defects of the last `days` days with each
    reviewer's status, then each reviewer's miss rate."""
    since = now - timedelta(days=days)
    recent = [line for line in ledger if line["at"] >= since]
    if not recent:
        return f"No planted defects in the last {days} days: the experiments job plants them once a day (docs/schedules.md, \"Planted defects\").\n"
    planted: dict = {}
    for line in recent:
        key = (line["case"], line["at"].strftime("%Y-%m-%d"))
        planted.setdefault(key, {"line": line, "by": {}})["by"][line["reviewer"]] = line["status"]
    out = [f"Planted defects, the last {days} days ({len(planted)}):"]
    for (case, day), item in sorted(planted.items(), key=lambda kv: kv[0][1], reverse=True):
        line = item["line"]
        said = "; ".join(f"{who}: {_WORDS[item['by'][who]]}" for who in reviewers(recent) if who in item["by"])
        out.append(f"- {day} {case} {line['file']}:{line['line']} {line['kind'].replace('_', ' ')}: `{line['after'].strip()[:120]}` -> {said}")
    out.append("")
    out.append("Miss rate by reviewer (asked for changes for another reason counts as a miss; no verdict is left out):")
    for reviewer, s in summary(ledger, now, days).items():
        rate = "n/a" if s["miss_rate"] is None else f"{round(s['miss_rate'] * 100)}%"
        out.append(f"- {reviewer}: {rate} ({s['caught']} caught, {s['flagged']} flagged for something else, {s['missed']} missed, "
                   f"{s['unavailable']} no verdict, of {s['planted']})")
    return "\n".join(out) + "\n"
