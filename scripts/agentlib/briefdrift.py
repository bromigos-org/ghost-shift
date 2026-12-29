"""Which of a ticket's requirements the lead's brief lost (ticket 4235, from
"Lost Between Agents", arXiv 2612.21020): the weekly report's logic
(scripts/brief_drift_report.py; docs/how-it-works.md, "Requirements lost
between the ticket and the brief").

Read-only. It reads what the system already keeps and changes none of it:

  * the Runs ledger's start lines (markers.run_entries): which ghost run
    started on which issue, when, and the fingerprint of the issue's title
    and text it was handed (`task=`, markers.task_hash);
  * the issue itself: the brief the ghost received, and, quoted inside it,
    the words of the ticket the lead turned into that brief:
      - an item a tracker filed (agentlib/groom.py `restructure`): the lead's
        sections, then "The item as it was filed:" and the item's own words;
      - a ticket the lead filed from a person's message
        (agentlib/leadtickets.py `ticket_body`): the lead's brief, then the
        system's footer quoting the person ("His words:" / "The answer:");
  * the Unstick ledger (unstick.lines): a narrowing VECTOR made before the
    run, whose Reason and Done when replace the brief's acceptance
    (agentlib/effectivescope.py `Scope.body`);
  * the Reviews ledger (markers.ledger_entries, refusals.cause): whether the
    run's work was sent back by a reviewer (the gate or the second).

A ticket's requirements are its "Done when" lines (its acceptance check) and
each sentence that states a limit (must, never, do not, read-only, without,
at most, unchanged ...). Each is looked for in the brief the lead wrote above
the quoted ticket: `kept` when it is there word for word (case, spacing and
markup aside), `altered` when the closest sentence of the brief is like it
(`ALTERED_RATIO`) but not the same, `dropped` otherwise. For a narrowed run
the brief is the narrowing, and a requirement it does not keep is
`narrowed`: the lead's own authenticated decision, counted apart from drift.

The quoted ticket still travels below the brief as provenance, so `dropped`
means "not restated in the lead's instructions", never "the ghost could not
see it". An issue that quotes no ticket has nothing to compare and is named,
not counted; so is a brief whose text no longer matches the run's `task=`
(edited since, or carrying opt-in lines whose sources this cannot rebuild):
what the ghost received then is not known.

Standard library only.
"""

from __future__ import annotations

import difflib
import re
from datetime import datetime, timedelta

from . import markers, refusals, unstick
from .effectivescope import KEEPS_ACCEPTANCE
from .leadtickets import FOOTER_START

DAYS = 7
# A sentence of the brief this like a requirement (difflib's ratio, 0..1) is
# the requirement changed, not dropped.
ALTERED_RATIO = 0.6
REVIEW_CAUSES = ("gate", "second")
STATES = ("kept", "altered", "dropped", "narrowed")
LOST = ("altered", "dropped")

FILED = "The item as it was filed:"
NARROWED_HEAD = "The authenticated lead decision narrows this ticket's acceptance."
_TRACKER_FOOTER = re.compile(r"\n-{3,}[ \t]*\nFiled for a ghost from [A-Za-z]{1,40}\.")
_LEAD_FOOTER = re.compile(r"\n-{3,}[ \t]*\n" + re.escape(FOOTER_START))
_LEAD_QUOTE = re.compile(r'^(?:His words|The answer): "(.*)"[ \t]*$', re.M)
_DONE_WHEN = re.compile(r"\A\W*done when\W*?:\**\s*(.+)\Z", re.I | re.S)
_LIMIT = re.compile(r"\b(?:must|never|do not|don't|does not|should not|shall not|may not|can't|cannot|read-only|without|at most|at least|"
                    r"no more than|unchanged|stays? the same)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9`\"'(])")
_MARKUP = re.compile(r"[*_`>#]+")
_BULLET = re.compile(r"\A\s*(?:[-*+]|[0-9]{1,2}[.)])\s+")


def norm(text: str) -> str:
    """Lower case, markup and spacing aside, no closing stop."""
    words = " ".join(_MARKUP.sub(" ", str(text or "")).lower().split())
    return words.strip(" .;:,\"'")


def ticket_and_brief(body: str) -> tuple[str, str, str]:
    """(the ticket's own words as the issue quotes them, the brief the lead
    wrote above them, where they came from: `tracker`, `lead` or '' when the
    issue quotes no ticket)."""
    text = str(body or "").replace("\r\n", "\n")
    if FILED in text:
        brief, ticket = text.split(FILED, 1)
        footer = _TRACKER_FOOTER.search(ticket)
        return (ticket[:footer.start()] if footer else ticket).strip(), brief.strip(), "tracker"
    footer = _LEAD_FOOTER.search(text)
    if footer:
        quote = _LEAD_QUOTE.search(text[footer.end():])
        if quote and quote.group(1).strip():
            return quote.group(1).strip(), text[:footer.start()].strip(), "lead"
    return "", text.strip(), ""


def sentences(text: str) -> list[str]:
    """The text's sentences, a line's bullet and heading marks taken off."""
    out = []
    for line in str(text or "").split("\n"):
        line = _BULLET.sub("", line).strip()
        if not line or line.startswith("#"):
            continue
        out.extend(part.strip() for part in _SENTENCE.split(line) if part.strip())
    return out


def requirements(ticket: str) -> list[dict]:
    """[{kind: `acceptance` | `constraint`, text}] of the ticket's words, each once."""
    out, seen = [], set()
    for sentence in sentences(ticket):
        done = _DONE_WHEN.match(_MARKUP.sub("", sentence).strip())
        kind, said = ("acceptance", done.group(1).strip()) if done else ("constraint", sentence)
        if kind == "constraint" and not _LIMIT.search(said):
            continue
        key = norm(said)
        if key and key not in seen:
            seen.add(key)
            out.append({"kind": kind, "text": said})
    return out


def compare(items: list[dict], brief: str, narrowed: bool = False) -> list[dict]:
    """Each requirement with its `state` in the brief, and `now`: the
    closest sentence of the brief when it is not kept word for word."""
    whole = norm(" ".join(sentences(brief)))
    candidates = [(norm(s), s) for s in sentences(brief)]
    out = []
    for item in items:
        want = norm(item["text"])
        if want and want in whole:
            out.append({**item, "state": "kept", "now": ""})
            continue
        ratio, now = max(((difflib.SequenceMatcher(None, want, have).ratio(), said) for have, said in candidates), default=(0.0, ""))
        state = "narrowed" if narrowed else ("altered" if ratio >= ALTERED_RATIO else "dropped")
        out.append({**item, "state": state, "now": now if ratio >= ALTERED_RATIO else ""})
    return out


def narrowing_for(lines: list[dict], repo: str, issue: int, at: datetime | None, task: str) -> dict | None:
    """The narrowing that held for a run started at `at` on that task, as
    agentlib/effectivescope.py `resolve` binds one: the newest `narrow` line
    on the issue before the start, with a Done when, for the same task, and
    no later ruling before the start that changes acceptance. None otherwise."""
    if at is None:
        return None
    before = [line for line in lines if line["repo"] == repo and line["issue"] == int(issue) and line["where"] == "issue" and line["at"] <= at]
    narrowed = [line for line in before if line["move"] == "narrow"]
    if not narrowed:
        return None
    chosen = narrowed[-1]
    later = before[before.index(chosen) + 1:]
    if any(line["move"] not in KEEPS_ACCEPTANCE for line in later) or not chosen["done_when"]:
        return None
    if task and chosen.get("task_hash") and chosen["task_hash"] != task:
        return None
    return chosen


def sent_back(reviews: list, repo: str, issue: int, start: datetime, until: datetime | None) -> tuple[bool, bool]:
    """(reviewed, sent back by a reviewer) for the work on repo#issue between
    its start and the next start of the same work (`until`, or open)."""
    found = [entry for entry in reviews if entry.repo == repo and entry.issue == int(issue) and entry.at is not None
             and entry.at >= start and (until is None or entry.at < until)]
    reviewed = [entry for entry in found if entry.verdict in ("approve", *refusals.SENT_BACK)]
    return bool(reviewed), any(refusals.cause(entry) in REVIEW_CAUSES for entry in reviewed)


def _issue_key(item: dict) -> tuple[str, int] | None:
    number = item.get("number")
    if isinstance(number, bool) or not isinstance(number, int):
        return None
    repo = item.get("repo")
    if not isinstance(repo, str) or not repo:
        url = str(item.get("repository_url") or "")
        repo = url.rstrip("/").rsplit("/", 1)[-1] if "/" in url else ""
    return (repo, number) if repo else None


def issues_by_key(items: list[dict]) -> dict:
    """{(repo, number): {title, body}} of the issue objects given."""
    out = {}
    for item in items:
        key = _issue_key(item) if isinstance(item, dict) else None
        if key is not None:
            out[key] = {"title": str(item.get("title") or ""), "body": str(item.get("body") or "")}
    return out


def _rate(group: list[dict]) -> dict:
    reviewed = [row for row in group if row["reviewed"]]
    back = [row for row in reviewed if row["sent_back"]]
    return {"runs": len(group), "reviewed": len(reviewed), "sent_back": len(back),
            "rate": round(len(back) / len(reviewed), 3) if reviewed else None}


def report(run_comments: list, review_comments: list, issues: list, until: datetime, days: int = DAYS,
           unstick_comments: list | None = None, author: str = "github-actions[bot]") -> dict:
    """The week's report. Reads only what it is given; changes nothing."""
    since = until - timedelta(days=days)
    starts_all = [e for e in markers.run_entries(run_comments, author) if e["kind"] == "start" and e["at"] is not None]
    reviews = markers.ledger_entries(review_comments, author)
    lines = unstick.lines(unstick_comments or [], author)
    found = issues_by_key(issues)
    rows, unread = [], []
    for entry in starts_all:
        if not since <= entry["at"] < until:
            continue
        where = f"{entry['repo']}#{entry['issue']}"
        if not entry["issue"]:
            unread.append({"run": entry["run"], "issue": entry.get("subject") or where, "why": "work with no issue: no brief kept to read"})
            continue
        issue = found.get((entry["repo"], entry["issue"]))
        if issue is None:
            unread.append({"run": entry["run"], "issue": where, "why": "the issue was not in the issues given"})
            continue
        if not entry["task"] or markers.task_hash(issue["title"], issue["body"]) != entry["task"]:
            unread.append({"run": entry["run"], "issue": where,
                           "why": "the issue no longer reads as the run's task= says (edited since, or opt-in lines): what the ghost received is not known"})
            continue
        ticket, brief, source = ticket_and_brief(issue["body"])
        if not source:
            unread.append({"run": entry["run"], "issue": where, "why": "the issue quotes no ticket the lead turned into it"})
            continue
        chosen = narrowing_for(lines, entry["repo"], entry["issue"], entry["at"], entry["task"])
        if chosen is not None:
            brief = f"Reason: {chosen['why']}\nDone when: {chosen['done_when']}"
        items = compare(requirements(ticket), brief, narrowed=chosen is not None)
        later = [e["at"] for e in starts_all if (e["repo"], e["issue"]) == (entry["repo"], entry["issue"]) and e["at"] > entry["at"]]
        reviewed, back = sent_back(reviews, entry["repo"], entry["issue"], entry["at"], min(later) if later else None)
        counts = {state: sum(1 for item in items if item["state"] == state) for state in STATES}
        rows.append({"run": entry["run"], "issue": where, "at": markers.iso(entry["at"]), "source": source, "narrowing": chosen is not None,
                     "requirements": len(items), **counts, "lost": [item for item in items if item["state"] != "kept"],
                     "reviewed": reviewed, "sent_back": back})
    with_drop = [row for row in rows if not row["narrowing"] and (row["altered"] or row["dropped"])]
    without = [row for row in rows if not row["narrowing"] and not (row["altered"] or row["dropped"])]
    narrowed = [row for row in rows if row["narrowing"]]
    return {"since": markers.iso(since), "until": markers.iso(until), "days": days, "briefs": rows, "unread": unread,
            "dropped": sum(row["dropped"] for row in rows), "altered": sum(row["altered"] for row in rows),
            "narrowed_requirements": sum(row["narrowed"] for row in rows),
            "with_drop": _rate(with_drop), "without_drop": _rate(without), "narrowed_runs": _rate(narrowed)}


def _percent(group: dict) -> str:
    if group["rate"] is None:
        return f"no reviewed run ({group['runs']} runs)"
    return f"{group['sent_back']} of {group['reviewed']} reviewed ({round(group['rate'] * 100)}%; {group['runs']} runs)"


def text(found: dict) -> str:
    """The report as plain text for a person."""
    out = [f"Requirements lost between the ticket and the brief, {found['since']} to {found['until']}:",
           f"{len(found['briefs'])} briefs compared, {len(found['unread'])} runs not compared.",
           f"Dropped: {found['dropped']}. Altered: {found['altered']}. Narrowed by the lead: {found['narrowed_requirements']}.",
           f"Sent back by review, runs with a drop: {_percent(found['with_drop'])}.",
           f"Sent back by review, runs without a drop: {_percent(found['without_drop'])}.",
           f"Sent back by review, narrowed runs: {_percent(found['narrowed_runs'])}."]
    for row in found["briefs"]:
        out.append("")
        out.append(f"{row['issue']} run {row['run']} ({row['at']}, from the {row['source']}{', narrowed' if row['narrowing'] else ''}): "
                   f"{row['requirements']} requirements, {row['dropped']} dropped, {row['altered']} altered"
                   + (f", {row['narrowed']} narrowed" if row["narrowing"] else "")
                   + (", sent back by review" if row["sent_back"] else ", reviewed" if row["reviewed"] else ", not reviewed"))
        for item in row["lost"]:
            out.append(f"  - {item['state']} {item['kind']}: {item['text']}" + (f" (brief: {item['now']})" if item["now"] else ""))
    if found["unread"]:
        out.append("")
        out.append("Not compared:")
        out.extend(f"  - {row['issue']} run {row['run']}: {row['why']}" for row in found["unread"])
    return "\n".join(out)
