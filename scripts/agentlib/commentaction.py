"""Whether a reviewer's comments on ghost pull requests led to a change
(ticket 3486, the read-only first step of ticket 3102; scripts/
reviewer_action_report.py).

A **comment** is one reason of one reviewer verdict in the `Reviews` ledger
(the gate's or the second reviewer's, approve or request changes) on a
ticket whose ghost pull request merged in the window, given after that
ticket's previous merge and before this one. A point that checks out
(`[ok]`, `[pass]`, `[fixed]`), "(the reviewer gave no reasons)", a check's
refusal (`markers.PRE_GATE_ERRORS`, the checks' restatement of an earlier
send-back) and an unavailable reviewer are not comments.

Each comment gets one label, with a reason code:

- **ignored**:
  - `follow_up`: the reviewer's point was turned into a follow-up
    (`[follow-up]`): it did not change this pull request;
  - `merged_as_is`: the commit it was said on is the commit that merged:
    nothing was changed after it;
  - `said_again`: any verdict on the next reviewed commit (a different
    one; the gate's or the second reviewer's, in either order) still says
    it (the same heading, or for a comment without one the same words).
- **acted on**:
  - `not_said_again`: the next reviewed commit got verdicts and none of
    them says it any more (by heading). Like `findingrecord`'s catch, but
    without needing an approval.
- **unclear**:
  - `no_later_review`: commits came after it but no later verdict on
    another commit says either way;
  - `no_heading`: the comment has no heading and the next verdict does not
    repeat its words: it may have been fixed, or said again in other words.

Reads only what it is given: comment lists in the shape GitHub returns. It
decides nothing and writes nothing but the page its caller asks for.
Standard library only.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import markers, repeats

DAYS = 30
LABELS = ("acted_on", "ignored", "unclear")
LABEL_WORDS = {"acted_on": "acted on", "ignored": "ignored", "unclear": "unclear"}
WHY_WORDS = {
    "follow_up": "made a follow-up, not changed here",
    "merged_as_is": "the commit it was said on is the one that merged",
    "said_again": "said again on the next reviewed commit",
    "not_said_again": "no longer said on the next reviewed commit",
    "no_later_review": "no later review on another commit",
    "no_heading": "no heading, and the next review does not repeat its words",
}
REVIEWERS = ("gate", "second", "")
# A reason that is the system's, not the reviewer's (agentlib/verdict.py `_reason_lines`).
_NO_REASONS = "(the reviewer gave no reasons)"
_FOLLOW_UP = re.compile(r"^\s*(?:[-*]\s*)?\[follow-up\]", re.I)
QUOTE_CHARS = 90
# As markers.ledger_entries reads a verdict line's second row and its model.
_ENGINE = re.compile(r"\(engine ([a-z]{1,16})\)\s*$")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def review_entries(comments: list[dict], author: str) -> list:
    """The Reviews ledger's verdict lines by `author`, as markers.ReviewEntry,
    oldest first: the fields this report reads (repo, issue, subject, sha,
    verdict, risk, error, reasons, at, engine, round, model, by), parsed with
    markers.parse_review_marker and the second row as
    markers.ledger_entries reads them. Unlike ledger_entries it never asks
    whether a line was edited: that is the planner's question (an edited
    scope line counts for nothing there), and this report decides nothing;
    the ledger's reader classes stay as tests/test_ledger_classes.py has them."""
    out = []
    for comment in comments:
        if (comment.get("user") or {}).get("login") != author or not comment.get("created_at"):
            continue
        body = str(comment.get("body") or "")
        fields = markers.parse_review_marker(body)
        if not fields or "repo" not in fields or not fields.get("issue", "").isdigit():
            continue
        rows = body.splitlines()
        engine = _ENGINE.search(rows[1]) if len(rows) > 1 else None
        round_ = int(fields["round"]) if fields.get("round", "").isdigit() and len(fields["round"]) <= 2 else 0
        model = fields.get("model", "") if _MODEL.fullmatch(fields.get("model", "")) else ""
        by = fields.get("by", "") if re.fullmatch(r"[a-z_]{1,20}", fields.get("by", "")) else ""
        entry = markers.ReviewEntry(fields["repo"], fields["issue"], fields["sha"], fields["verdict"], fields["risk"], fields.get("error", ""),
                                    [line[2:].strip() for line in rows[1:] if line.startswith("- ")], markers.parse_time(comment["created_at"]),
                                    engine=engine.group(1) if engine else "", round_=round_, model=model, by=by)
        entry.subject = fields["subject"] if fields["issue"] == "0" and markers.SUBJECT_RE.fullmatch(fields.get("subject", "")) else ""
        out.append(entry)
    out.sort(key=lambda e: e.at)
    return out


def _key(repo, issue, subject) -> tuple:
    """One ticket's work: its repository, issue and (for an item's work with
    no issue) subject."""
    return (str(repo or ""), int(issue or 0), str(subject or ""))


def in_window(merged: list[dict], now: datetime, days: int = DAYS) -> list[dict]:
    """The merged lines of the last `days` days before `now`."""
    since = now - timedelta(days=days)
    return [m for m in merged if m.get("at") is not None and since <= m["at"] <= now]


def reviewer_verdict(entry) -> bool:
    """A verdict a reviewer gave: the gate's or the second reviewer's,
    approve or request changes, never a check's refusal or its restatement."""
    return (entry.verdict in ("approve", "request_changes") and entry.engine in REVIEWERS and entry.error not in markers.PRE_GATE_ERRORS
            and not markers.restates_review(entry))


def is_comment(reason: str) -> bool:
    text = str(reason or "").strip()
    if not text or text == _NO_REASONS:
        return False
    # A point that checks out is no comment (repeats.heading's own rule).
    return not repeats._PASSED.match(text)


def words(reason: str) -> str:
    """A reason's words without its tag, folded, for comparing two verdicts."""
    return " ".join(repeats._TAG.sub("", str(reason or ""), count=1).split()).lower()


def _said(entries) -> tuple[set, set]:
    """(headings, words) of the comments of the verdicts `entries`, together."""
    found = [r for entry in entries for r in entry.reasons if is_comment(r)]
    return {repeats.heading(r) for r in found} - {""}, {words(r) for r in found}


def label(reason: str, entry, later, merged_sha: str) -> tuple[str, str]:
    """(label, why) of one comment of `entry`. `later`: every reviewer
    verdict on the same ticket after `entry` on the next commit reviewed
    after `entry`'s (the gate's and the second reviewer's, in any order:
    one that says it again is enough), or []; `merged_sha`: the commit the
    merge was for."""
    if _FOLLOW_UP.match(str(reason)):
        return "ignored", "follow_up"
    if entry.sha == merged_sha:
        return "ignored", "merged_as_is"
    if not later:
        return "unclear", "no_later_review"
    headings, said = _said(later)
    found = repeats.heading(reason)
    if found:
        return ("ignored", "said_again") if found in headings else ("acted_on", "not_said_again")
    return ("ignored", "said_again") if words(reason) in said else ("unclear", "no_heading")


def _reviewer(entry) -> str:
    who = entry.engine or "gate"
    return f"{who} ({entry.model})" if entry.model else who


def _quote(reason: str) -> str:
    text = " ".join(repeats._TAG.sub("", str(reason or ""), count=1).split())
    text = text.replace("|", "/").replace("<", "&lt;").replace(">", "&gt;").replace("@", "(at)").replace("`", "'")
    return text if len(text) <= QUOTE_CHARS else text[:QUOTE_CHARS - 3].rstrip() + "..."


def comments(merged: list[dict], reviews: list, now: datetime, days: int = DAYS) -> list[dict]:
    """Every reviewer comment on the ghost pull requests merged in the last
    `days` days before `now`, labelled: [{repo, issue, subject, pr, merged_at,
    round, sha, reviewer, heading, quote, label, why}], by merge then verdict."""
    since = now - timedelta(days=days)
    merges = sorted((m for m in merged if m.get("at") is not None), key=lambda m: m["at"])
    verdicts: dict = {}
    for entry in reviews:
        if entry.at is not None and reviewer_verdict(entry):
            verdicts.setdefault(_key(entry.repo, entry.issue, entry.subject), []).append(entry)
    for found in verdicts.values():
        found.sort(key=lambda e: e.at)
    out: list[dict] = []
    previous: dict = {}
    for merge in merges:
        key = _key(merge.get("repo"), merge.get("issue"), merge.get("subject"))
        start = previous.get(key)
        previous[key] = merge["at"]
        if not since <= merge["at"] <= now:
            continue
        mine = [e for e in verdicts.get(key, []) if e.at <= merge["at"] and (start is None or e.at > start)]
        for n, entry in enumerate(mine):
            following = [e for e in mine[n + 1:] if e.sha != entry.sha]
            later = [e for e in following if e.sha == following[0].sha] if following else []
            for reason in entry.reasons:
                if not is_comment(reason):
                    continue
                name, why = label(reason, entry, later, merge["sha"])
                out.append({"repo": merge["repo"], "issue": merge["issue"], "subject": merge.get("subject", ""), "pr": merge["pr"],
                            "merged_at": markers.iso(merge["at"]), "round": entry.round, "sha": entry.sha, "reviewer": _reviewer(entry),
                            "heading": repeats.heading(reason), "quote": _quote(reason), "label": name, "why": why})
    return out


def _counts(rows: list[dict]) -> dict:
    counts = {name: 0 for name in LABELS}
    for row in rows:
        counts[row["label"]] += 1
    counts["total"] = len(rows)
    return counts


def _rate(counts: dict) -> str:
    """The share acted on of the comments that were labelled acted on or
    ignored (unclear ones are left out of the rate); '-' when none were."""
    decided = counts["acted_on"] + counts["ignored"]
    return f"{round(100 * counts['acted_on'] / decided)}%" if decided else "-"


def summary(rows: list[dict]) -> dict:
    """{total, merges, counts, by_reviewer: {name: counts}, by_heading: {heading: counts}}."""
    by_reviewer: dict = {}
    by_heading: dict = {}
    for row in rows:
        by_reviewer.setdefault(row["reviewer"], []).append(row)
        by_heading.setdefault(row["heading"] or "(no heading)", []).append(row)
    return {"counts": _counts(rows), "merges": len({(r["repo"], r["issue"], r["subject"], r["pr"]) for r in rows}),
            "by_reviewer": {k: _counts(v) for k, v in by_reviewer.items()}, "by_heading": {k: _counts(v) for k, v in by_heading.items()}}


def _table(title: str, groups: dict) -> list[str]:
    lines = [f"| {title} | Comments | Acted on | Ignored | Unclear | Acted-on rate |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for name in sorted(groups, key=lambda k: (-groups[k]["total"], k)):
        c = groups[name]
        lines.append(f"| {_quote(name)} | {c['total']} | {c['acted_on']} | {c['ignored']} | {c['unclear']} | {_rate(c)} |")
    return lines


def page(rows: list[dict], now: datetime, days: int = DAYS, merges_in_window: int | None = None) -> str:
    """The dossier page, in Markdown."""
    total = summary(rows)
    c = total["counts"]
    lines = ["# Reviewer comments: acted on, ignored or unclear", "",
             f"As of {markers.iso(now)}: the ghost pull requests merged in the last {days} days, every comment their reviewers gave "
             "(scripts/reviewer_action_report.py; how each is labelled: scripts/agentlib/commentaction.py).", "", "## Result", ""]
    if merges_in_window is not None:
        lines.append(f"- Merged ghost pull requests in the window: {merges_in_window}; with at least one reviewer comment: {total['merges']}.")
    lines += [f"- Reviewer comments: {c['total']}: {c['acted_on']} acted on, {c['ignored']} ignored, {c['unclear']} unclear.",
              f"- Acted-on rate (acted on of acted on and ignored; unclear left out): {_rate(c)}.", ""]
    if not rows:
        lines += ["No reviewer comment on a ghost pull request merged in the window.", ""]
    else:
        lines += ["## By reviewer", ""] + _table("Reviewer", total["by_reviewer"]) + [""]
        lines += ["## By finding heading", ""] + _table("Heading", total["by_heading"]) + [""]
    lines += ["## How a comment is labelled", ""]
    lines += [f"- **{LABEL_WORDS[name]}**: " + "; ".join(WHY_WORDS[why] for why in whys) + "."
              for name, whys in (("acted_on", ("not_said_again",)), ("ignored", ("follow_up", "merged_as_is", "said_again")),
                                 ("unclear", ("no_later_review", "no_heading")))]
    lines.append("")
    if rows:
        lines += ["## Every comment", "", "| Pull request | Round | Commit | Reviewer | Comment | Label | Why |", "| --- | ---: | --- | --- | --- | --- | --- |"]
        for row in rows:
            where = f"{row['repo']}#{row['pr']}" + (f" ({row['subject']})" if row["subject"] else f" (issue {row['issue']})")
            lines.append(f"| {where} | {row['round'] or '-'} | {row['sha'][:12]} | {_quote(row['reviewer'])} | {row['quote']} | "
                         f"{LABEL_WORDS[row['label']]} | {WHY_WORDS[row['why']]} |")
        lines.append("")
    return "\n".join(lines)
