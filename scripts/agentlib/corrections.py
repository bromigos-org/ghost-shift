"""The week's corrections, for the correction flywheel's first step
(docs/schedules.md, "Corrections").

A ghost is corrected when a reviewer asks for changes, when the same finding
comes back on ticket after ticket, or when a merged change is reverted. Each
of those is a signal, collected here by code from the engine's own records
(the Reviews ledger and the agents' pull requests in the snapshot), for a
weekly `kind: corrections` job. The model then applies one attribution test
to each signal, "could the ghost have reached the right answer from the
materials it had?", and proposes the smallest edit to the knowledge the
ghosts read (a decision record, a prompt line, a doc section) for the ones
that need one. Every signal is also a case: kept here with what the replay
suite needs to find it again (repository, issue, commit), so the edit can be
proved on the case that triggered it and the case kept as a regression
example.

Standard library only.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

__all__ = ["collect", "clause_counts", "FILE", "DAYS", "ATTRIBUTIONS", "MAX_SIGNALS", "MAX_CLAUSES"]

FILE = "_corrections.json"
DAYS = 7
MAX_SIGNALS = 40
MAX_CLAUSES = 30
MAX_REASON = 300
REPEAT_AT = 2                 # the same finding on this many tickets is a pattern
# The attribution test's answers (Meta's "organizational second brain"; the ticket's words).
ATTRIBUTIONS = ("knowledge_gap", "procedure_flaw", "ambiguity", "model_error")
_TAG = re.compile(r"^\[[a-z -]{1,20}(?:,[^\]]{0,30})?\]\s*", re.I)
_WORD = re.compile(r"[a-z][a-z0-9_.-]{2,}")
_STOP = {"the", "and", "for", "that", "this", "with", "not", "but", "are", "was", "its", "has", "have", "from", "into", "when", "should", "would",
         "could", "does", "there", "their", "which", "than", "then", "only", "also", "they", "will", "been", "being", "change", "changes", "file"}


def _time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _clean(reason: str) -> str:
    return " ".join(_TAG.sub("", str(reason or "")).split())[:MAX_REASON]


def _words(reason: str) -> frozenset:
    """A finding's content words, for spotting the same finding again."""
    return frozenset(w for w in _WORD.findall(_clean(reason).lower())[:16] if w not in _STOP)


SAME_AT = 0.5                 # Jaccard overlap of content words at which two findings are the same one


def collect(review_entries: list, repos: dict, bot_login: str, now: datetime, days: int = DAYS, records: list | None = None) -> dict:
    """The week's signals and their cases: {window, signals: [{id, kind,
    ...}], counts}. Kinds: `request_changes` (a reviewer asked for changes
    on a ghost's commit), `repeat` (the same finding on REPEAT_AT tickets or
    more), `revert` (a merged change was reverted). With `records` (the
    decision records, agentlib/decisions.py), also `clauses`: each clause
    the gate marked helped or misled in the window, with its counts and
    text, the most misled first (control#1298), so an edit names one clause."""
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=days)
    signals, clusters = [], []
    for entry in review_entries:
        at = _time(getattr(entry, "at", None))
        if at is None or at < since or getattr(entry, "verdict", "") not in ("reject", "request_changes"):
            continue
        if getattr(entry, "error", "") or getattr(entry, "engine", "") not in ("gate", "second", ""):
            continue
        reasons = [_clean(r) for r in (getattr(entry, "reasons", None) or []) if _clean(r)]
        if not reasons:
            continue
        ref = f"{entry.repo}#{entry.issue}"
        signals.append({"id": f"rc:{ref}:{str(entry.sha)[:12]}", "kind": "request_changes", "repo": entry.repo, "issue": entry.issue,
                        "sha": entry.sha, "by": getattr(entry, "engine", "") or "gate", "round": getattr(entry, "round", 0), "at": at.strftime("%Y-%m-%d"),
                        "finding": reasons[0], "more": reasons[1:3]})
        for reason in reasons[:3]:
            words = _words(reason)
            if len(words) < 3:
                continue
            # The first cluster whose first finding shares at least SAME_AT of its words.
            for cluster in clusters:
                if len(words & cluster["words"]) / len(words | cluster["words"]) >= SAME_AT:
                    cluster["hits"].append((ref, reason))
                    break
            else:
                clusters.append({"words": words, "hits": [(ref, reason)]})
    for cluster in sorted(clusters, key=lambda c: -len({r for r, _ in c["hits"]})):
        tickets = sorted({ref for ref, _ in cluster["hits"]})
        if len(tickets) >= REPEAT_AT:
            key = hashlib.sha256(" ".join(sorted(cluster["words"])).encode()).hexdigest()[:10]
            signals.append({"id": f"repeat:{key}", "kind": "repeat", "finding": cluster["hits"][0][1], "tickets": tickets[:10], "count": len(tickets)})
    bot = (bot_login or "").lower()
    for name, data in sorted(repos.items()):
        for item in (data or {}).get("closed_in_last_14_days") or []:
            merged = _time(item.get("merged_at"))
            if merged is None or merged < since or not str(item.get("title") or "").startswith("Revert "):
                continue
            signals.append({"id": f"revert:{name}#{item.get('number')}", "kind": "revert", "repo": name, "pr": item.get("number"),
                            "title": str(item.get("title"))[:200], "by_bot": str(item.get("author") or "").lower() == bot,
                            "at": merged.strftime("%Y-%m-%d")})
    order = {"repeat": 0, "revert": 1, "request_changes": 2}
    signals.sort(key=lambda s: (order[s["kind"]], s.get("at", ""), s["id"]))
    counts = {kind: sum(1 for s in signals if s["kind"] == kind) for kind in order}
    out = {"window": {"since": since.strftime("%Y-%m-%d"), "until": now.strftime("%Y-%m-%d"), "days": days},
           "signals": signals[:MAX_SIGNALS], "counts": counts, "more": max(0, len(signals) - MAX_SIGNALS),
           "attributions": list(ATTRIBUTIONS)}
    if records is not None:
        out["clauses"] = clause_counts(review_entries, records, since)
    return out


def clause_counts(review_entries: list, records: list, since: datetime) -> list[dict]:
    """The clauses the gate marked since `since` (decisions.tally): [{id,
    helped, misled, text}], the most misled first, at most MAX_CLAUSES."""
    from . import decisions
    window = [e for e in review_entries if (_time(getattr(e, "at", None)) or since) >= since and not getattr(e, "error", "")
              and getattr(e, "engine", "") in ("gate", "second", "")]
    counts = decisions.tally(window, records)
    texts = {c["id"]: c["text"] for r in decisions.in_force(records) for c in decisions.clauses(r)}
    rows = [{"id": cid, "helped": row["helped"], "misled": row["misled"], "text": texts.get(cid, "")[:400]}
            for cid, row in counts.items() if cid in texts]
    rows.sort(key=lambda r: (-r["misled"], -r["helped"], r["id"]))
    return rows[:MAX_CLAUSES]


# The smoke check: one representative week of corrections, built
# the way the weekly job reads them (the Reviews ledger's own lines through
# markers.ledger_entries, a decision record through decisions.parse), and the
# result `collect` must give for it. Run it where the job runs, before trusting
# its `_corrections.json`: `cd scripts && python3 -m agentlib.corrections --smoke`.
_SMOKE_NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
_SMOKE_GHOST = "acme-agent[bot]"
_SMOKE_RECORD = """# 20261210-090000 — Migrations keep their indexes

Status: accepted (the coordinator, 2026-12-10)

Migrations keep the indexes they touch.

A migration may drop an index only when it recreates it in the same change.

Where it lives: docs/migrations.md.
"""
_SMOKE_FINDING = "The migration drops the index users_email_idx and never recreates it."
_SMOKE_AGAIN = "The migration drops the index users_email_idx without recreating it."


def _smoke_week():
    """(review entries, snapshot repos, records) of the representative week."""
    from . import decisions, markers
    from .github import ACTIONS_BOT

    def line(repo, issue, sha, verdict, reasons, days_ago, engine="gate", error="", round_=0):
        body = markers.review_marker(verdict, "medium", sha, repo=repo, issue=issue, error=error, round_=round_)
        body += f"\nVerdict: {verdict} (engine {engine})\n" + "".join(f"- {reason}\n" for reason in reasons)
        at = markers.iso(_SMOKE_NOW - timedelta(days=days_ago))
        return {"user": {"login": ACTIONS_BOT}, "body": body, "created_at": at, "updated_at": at}

    comments = [
        line("site", 9, "b" * 40, "request_changes", [_SMOKE_FINDING], days_ago=3, engine="second"),
        line("app", 7, "a" * 40, "request_changes",
             ["[new] " + _SMOKE_AGAIN, "Add a test for the rollback.", "[20261210-090000.2 misled] The record said nothing about recreating."],
             days_ago=2, round_=1),
        line("app", 8, "c" * 40, "approve", ["[20261210-090000.1 helped] Kept the index."], days_ago=1),
        line("app", 10, "d" * 40, "request_changes", [_SMOKE_AGAIN, "[20261210-090000.2 misled] old"], days_ago=8),
        line("app", 11, "e" * 40, "request_changes", [_SMOKE_FINDING, "[20261210-090000.3 misled] checks"], days_ago=1, engine="checks", error="checks"),
    ]
    merged = lambda days: markers.iso(_SMOKE_NOW - timedelta(days=days))  # noqa: E731
    repos = {"app": {"closed_in_last_14_days": [
        {"number": 30, "title": 'Revert "Fast path"', "author": _SMOKE_GHOST, "merged_at": merged(2)},
        {"number": 32, "title": "Revert an old thing", "author": _SMOKE_GHOST, "merged_at": merged(10)},
        {"number": 33, "title": "Revert never merged", "author": _SMOKE_GHOST, "merged_at": None},
        {"number": 34, "title": "Fix the fast path", "author": _SMOKE_GHOST, "merged_at": merged(1)},
    ]}, "site": {"closed_in_last_14_days": []}}
    return markers.ledger_entries(comments, ACTIONS_BOT), repos, [decisions.parse("20261210-090000-migrations.md", _SMOKE_RECORD)]


def smoke() -> list[str]:
    """The smoke check's problems: [] when `collect` gives the expected
    result for the representative week, else one line per difference."""
    reviews, repos, records = _smoke_week()
    found = collect(reviews, repos, _SMOKE_GHOST, _SMOKE_NOW, records=records)
    expected = {
        "window": {"since": "2026-12-11", "until": "2026-12-18", "days": 7},
        "signals": [
            # The repeat's id: the first 10 hex of sha256 of the first finding's sorted content words
            # ("drops index it. migration never recreates users_email_idx").
            {"id": "repeat:1277e23f1c", "kind": "repeat", "finding": _SMOKE_FINDING, "tickets": ["app#7", "site#9"], "count": 2},
            {"id": "revert:app#30", "kind": "revert", "repo": "app", "pr": 30, "title": 'Revert "Fast path"', "by_bot": True, "at": "2026-12-16"},
            {"id": "rc:site#9:" + "b" * 12, "kind": "request_changes", "repo": "site", "issue": 9, "sha": "b" * 40, "by": "second", "round": 0,
             "at": "2026-12-15", "finding": _SMOKE_FINDING, "more": []},
            {"id": "rc:app#7:" + "a" * 12, "kind": "request_changes", "repo": "app", "issue": 7, "sha": "a" * 40, "by": "gate", "round": 1,
             "at": "2026-12-16", "finding": _SMOKE_AGAIN,
             "more": ["Add a test for the rollback.", "[20261210-090000.2 misled] The record said nothing about recreating."]},
        ],
        "counts": {"repeat": 1, "revert": 1, "request_changes": 2},
        "more": 0,
        "attributions": list(ATTRIBUTIONS),
        "clauses": [
            {"id": "20261210-090000.2", "helped": 0, "misled": 1,
             "text": "A migration may drop an index only when it recreates it in the same change."},
            {"id": "20261210-090000.1", "helped": 1, "misled": 0, "text": "Migrations keep the indexes they touch."},
        ],
    }
    problems = [f"{key}: expected {expected[key]!r}, got {found.get(key)!r}" for key in expected if found.get(key) != expected[key]]
    problems += [f"{key}: not expected, got {found[key]!r}" for key in found if key not in expected]
    return problems


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="python3 -m agentlib.corrections", description="The week's corrections module.")
    parser.add_argument("--smoke", action="store_true", help="run the module on a representative correction and check its result")
    args = parser.parse_args(argv)
    if not args.smoke:
        parser.print_help()
        return 2
    problems = smoke()
    if problems:
        print("corrections smoke: FAILED")
        for problem in problems:
            print(f"- {problem}")
        return 1
    print("corrections smoke: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
