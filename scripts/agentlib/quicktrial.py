"""Quick tickets on the lab's model first, with a clean hand-off (ticket 1552;
business.yml `work_local.quick_first`; docs/how-it-works.md "Quick tickets on
the lab first").

A ticket of the quick lane (`writers.lanes.quick`) starts on the lab's model
under a hard turn and time limit. The attempt hands off to a clean start on a
frontier family (Claude or GPT), with the lab's handoff note as its brief,
when its checks failed twice, it hit a limit, it committed nothing, it changed
a file outside the ticket's `agent-may-edit:` lines, or its review said high
risk. The trial is measured from the run ledger, and after `trial_tickets`
quick tickets the lab stays first only if starts per merge are within
`keep_within_pct` of the 30 days before the trial; the decision is a line in
the Quick trial ledger, written once.

Standard library only.
"""

from __future__ import annotations

import fnmatch
import json
import re
from datetime import datetime, timedelta

QUICK = "quick"
# Why a lab attempt handed off (a start line's `handoff=`).
REASONS = ("checks", "limit", "no_commit", "outside", "high_risk", "failed")
REASON_WORDS = {"checks": "its checks failed twice", "limit": "it hit its turn or time limit", "no_commit": "it committed nothing",
                "outside": "it changed a file outside the ticket's agent-may-edit lines", "high_risk": "its review said high risk",
                "failed": "its attempt failed"}
OUTSIDE_WORDS = "outside the ticket's agent-may-edit files"
TITLE = "Quick trial"
BODY = ("The quick lane's trial on the lab's model (business.yml `work_local.quick_first`): when it began, with the 30 days before as its "
        "baseline, and its decision, written once by the tick. Do not edit.")
MONTHS = 12
BASELINE_DAYS = 30
# A trial ticket counts once merged, or once its last start is this old.
SETTLED_DAYS = 3
_LINE = re.compile(r"\A<!-- agent-quick-trial event=(begin|keep|stop) run=([0-9]{1,15}) -->\n```json\n(\{[^\n]{1,4000}\})\n```")


def may_edit(item: dict) -> list:
    """The paths a ticket's `agent-may-edit:` lines name."""
    return [p.strip("`'\"") for line in re.findall(r"(?im)^\s*agent-may-edit:\s*(.+)$", str(item.get("body") or ""))
            for p in re.split(r"[\s,]+", line.strip()) if p.strip("`'\"")]


def labels_of(item: dict) -> set:
    return {str(label.get("name") if isinstance(label, dict) else label).lower() for label in item.get("labels") or []}


# The ticket's own "Size and risk" (docs/coordination.md, the ticket standard):
# the lead's `### Size and risk` section on the issue, else the item's inline
# "Size and risk." as filed. Its first words name the size.
_SIZE_HEADING = re.compile(r"(?im)^#{1,6}[ \t]*Size and risk[ \t]*\n+[ \t]*([^\n]{1,80})")
_SIZE_INLINE = re.compile(r"(?i)\bSize and risk\.[ \t]+([^\n]{1,80})")
# "Small: ...", "Small, ...", "Small.", "S, about 300 lines": small; never
# "Small to medium", "Small for you", "Usually small", "Not known".
_SMALL = re.compile(r"(?i)\A(?:small|s)[ \t]*(?:[:,.;(]|\Z|[-\u2013\u2014][ \t])")
SMALL_LABEL = "small"
# "Small" alone is not enough (2026-12-07): the first five quick lab attempts
# were "Small: about 150 / 200 / 300 lines" or "one page on each site", and all
# five ended at the 30-minute or 40-turn limit with no file changed. Small is
# quick only with a stated size of at most this many lines, or when it names
# one file, one line, a typo or a rename.
QUICK_MAX_LINES = 60
_LINES = re.compile(r"(?i)(\d[\d,]*)\s*(?:lines?|loc)\b")
_TINY = re.compile(r"(?i)\b(?:(?:one|1|a single|single)[ \t]+(?:file|line)|typos?|renam(?:e|es|ed|ing))\b")


def stated_small(item: dict) -> bool:
    """Does the ticket's own "Size and risk" call it small? (ticket 1552: the
    lead writes the size there, and Plane's labels never reach the issue, so
    a groomed small ticket counts as the label `small`.) Small and at most
    QUICK_MAX_LINES stated lines, or small and naming one file, one line, a
    typo or a rename."""
    body = str(item.get("body") or "").replace("\r\n", "\n")
    found = _SIZE_HEADING.search(body) or _SIZE_INLINE.search(body)
    if not (found and _SMALL.match(found.group(1).strip())):
        return False
    size = found.group(1)
    lines = [int(n.replace(",", "")) for n in _LINES.findall(size)]
    if lines:
        return max(lines) <= QUICK_MAX_LINES
    return bool(_TINY.search(size))


def lane_of(lanes, item: dict):
    """The first lane (business.yml order) one of the ticket's labels names,
    whose word is a whole word of its title, or one of whose paths an
    `agent-may-edit:` path matches; None when none does. A ticket whose own
    "Size and risk" calls it small (`stated_small`) has the label `small`."""
    labels, title, paths = labels_of(item), str(item.get("title") or "").lower(), may_edit(item)
    if stated_small(item):
        labels = labels | {SMALL_LABEL}
    for lane in lanes or ():
        if labels & set(lane.labels):
            return lane
        if any(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", title) for word in lane.words):
            return lane
        if any(fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path.rstrip("/") + "/x", pattern) for path in paths for pattern in lane.paths):
            return lane
    return None


def lab_limits(cfg, family: str, item: dict) -> dict | None:
    """A lab run's limits on a quick ticket: {max_turns, max_minutes, scope}
    (scope: its `agent-may-edit:` paths, empty when it names none), or None."""
    quick = getattr(cfg, "work_local_quick_first", None)
    lane = lane_of(getattr(cfg, "writers_lanes", ()), item) if quick and family == "lab" else None
    if lane is None or lane.name != QUICK:
        return None
    return {"max_turns": quick["max_turns"], "max_minutes": quick["max_minutes"], "scope": may_edit(item)}


def outside(paths: list, scope: list) -> list:
    """The changed paths none of the ticket's `agent-may-edit:` paths covers."""
    return [p for p in paths if not any(p == s or fnmatch.fnmatch(p, s) or p.startswith(s.rstrip("/") + "/") for s in scope)]


def reason_of(note: dict | None) -> str:
    """Why a lab attempt that published nothing handed off, from its handoff note."""
    ended, work = str((note or {}).get("ended") or ""), str((note or {}).get("work") or "")
    if OUTSIDE_WORDS in ended:
        return "outside"
    if re.search(r"-(?:turn|minute) limit", ended):
        return "limit"
    if "without committing" in ended or work == "none":
        return "no_commit"
    return "failed"


def line(event: str, run: int, data: dict) -> str:
    return f"<!-- agent-quick-trial event={event} run={int(run)} -->\n```json\n{json.dumps(data, sort_keys=True)}\n```"


def lines(comments: list, author: str) -> list:
    """The ledger's lines `author` wrote, oldest first: [{event, run, data, at}]."""
    out = []
    for comment in comments:
        match = _LINE.match(comment.get("body") or "")
        if (comment.get("user") or {}).get("login") != author or not match:
            continue
        try:
            data = json.loads(match.group(3))
        except ValueError:
            continue
        out.append({"event": match.group(1), "run": int(match.group(2)), "data": data if isinstance(data, dict) else {}, "at": comment.get("created_at") or ""})
    return sorted(out, key=lambda e: e["at"])


def measure(run_lines: list, merged_lines: list, since: datetime, until: datetime | None, now: datetime, limit: int = 0) -> dict:
    """The quick lane's tickets first started in [since, until) (the first
    `limit` of them, when given), from the run ledger: tickets, merged, starts
    per merge, the lab's solve share (merged with only lab starts), hand-offs
    by reason, the median minutes from first start to merge, and whether every
    ticket counted has settled (merged, or no start for SETTLED_DAYS)."""
    starts = [e for e in run_lines if e.get("kind") == "start" and e.get("at") is not None and not e.get("trial")]
    first: dict = {}
    for e in starts:
        if e.get("why") == f"lane:{QUICK}":
            first.setdefault((e["repo"], e["issue"]), e["at"])
    keys = sorted((k for k, at in first.items() if at >= since and (until is None or at < until)), key=lambda k: first[k])
    keys = keys[:limit] if limit else keys
    merged = {(m["repo"], m["issue"]): m["at"] for m in merged_lines if m.get("at") is not None}
    count, solved, minutes, reasons, settled = 0, 0, [], {}, True
    for key in keys:
        mine = [e for e in starts if (e["repo"], e["issue"]) == key and e["at"] >= first[key]]
        count += len(mine)
        for e in mine:
            if e.get("handoff"):
                reasons[e["handoff"]] = reasons.get(e["handoff"], 0) + 1
        done = merged.get(key)
        if done is not None and done >= first[key]:
            minutes.append(int((done - first[key]).total_seconds() // 60))
            solved += all(e.get("family") == "lab" for e in mine)
        elif now - max(e["at"] for e in mine) < timedelta(days=SETTLED_DAYS):
            settled = False
    minutes.sort()
    return {"tickets": len(keys), "merged": len(minutes), "starts": count, "starts_per_merge": round(count / len(minutes), 2) if minutes else None,
            "lab_solved": solved, "handoffs": reasons, "median_minutes": minutes[len(minutes) // 2] if minutes else None, "settled": settled}


def verdict(trial: dict, baseline: dict, keep_within_pct: int) -> str:
    """`keep` (the lab stays first) or `stop`: starts per merge over the
    baseline's by more than `keep_within_pct` is a stop; so is no merge at
    all. With no baseline to compare (no merged quick ticket before), keep.
    The limit is the baseline's own starts over merges raised by the share
    before anything is rounded: `starts_per_merge` is rounded to
    two places for display, so where both sides carry their counts the
    comparison is made on those, exactly; a side without them (an older
    ledger line) falls back to its `starts_per_merge`."""
    ours, theirs = trial.get("starts_per_merge"), baseline.get("starts_per_merge")
    if ours is None:
        return "stop"
    if not theirs:
        return "keep"
    counts = [m.get(k) for m in (trial, baseline) for k in ("starts", "merged")]
    if all(type(c) is int for c in counts) and counts[1] > 0 and counts[3] > 0:
        our_starts, our_merged, their_starts, their_merged = counts
        over = our_starts * their_merged * 100 > their_starts * our_merged * (100 + keep_within_pct)
        return "stop" if over else "keep"
    return "stop" if ours > theirs * (1 + keep_within_pct / 100) else "keep"


def words(state: str, trial: dict, baseline: dict, wanted: int) -> str:
    """The tick summary's line on the trial."""
    def spm(m: dict) -> str:
        return "no merge yet" if m.get("starts_per_merge") is None else f"{m['starts_per_merge']} starts per merge"
    handoffs = ", ".join(f"{REASON_WORDS.get(k, k)} {n}" for k, n in sorted(trial.get("handoffs", {}).items())) or "none"
    share = f"{trial.get('lab_solved', 0)} of {trial.get('merged', 0)} merged with the lab alone"
    head = {"running": f"Quick tickets on the lab first, trial running ({trial.get('tickets', 0)} of {wanted} tickets)",
            "keep": "Quick tickets on the lab first: kept after the trial", "stop":
            "Quick tickets on the lab first: STOPPED after the trial (starts per merge too far over the baseline); the quick lane goes to Claude and GPT"}[state]
    minutes = f"; median {trial['median_minutes']} min to merge" if trial.get("median_minutes") is not None else ""
    return f"{head}: {spm(trial)} against {spm(baseline)} before; {share}{minutes}; hand-offs: {handoffs}."
