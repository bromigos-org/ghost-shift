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

__all__ = ["collect", "FILE", "DAYS", "ATTRIBUTIONS", "MAX_SIGNALS"]

FILE = "_corrections.json"
DAYS = 7
MAX_SIGNALS = 40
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


def collect(review_entries: list, repos: dict, bot_login: str, now: datetime, days: int = DAYS) -> dict:
    """The week's signals and their cases: {window, signals: [{id, kind,
    ...}], counts}. Kinds: `request_changes` (a reviewer asked for changes
    on a ghost's commit), `repeat` (the same finding on REPEAT_AT tickets or
    more), `revert` (a merged change was reverted)."""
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
    return {"window": {"since": since.strftime("%Y-%m-%d"), "until": now.strftime("%Y-%m-%d"), "days": days},
            "signals": signals[:MAX_SIGNALS], "counts": counts, "more": max(0, len(signals) - MAX_SIGNALS),
            "attributions": list(ATTRIBUTIONS)}
