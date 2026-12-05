"""What became of each work run, as scores on its trace (the related change;
docs/how-it-works.md, "What a run spent"; the Dossier "Model costs and
quality", docs/schedules.md).

Counted by code from this repository's own ledgers, never by a model:

- `review_verdict` (categorical: approve, reject, error): each review of a
  work run (the Reviews ledger's line, `run=` the work run);
- `merged_7d`, `merged_30d` (boolean): whether a labelling's change merged
  within 7 and 30 days of its first start (the Runs ledger's start lines
  and merged lines), on the run it merged on, else on its last work run;
- `merged_hours` (numeric): from the labelling's first start to the merge;
- `reverted_7d`, `reverted_30d` (boolean): whether a merged change was
  reverted within 7 and 30 days (a merged pull request in the organisation
  that names it: GitHub's "Reverts <org>/<repo>#<n>", or git's "This
  reverts commit <sha>");
- `fixed_again_7d`, `fixed_again_30d` (boolean): whether the same ticket
  was started again under a new labelling within 7 and 30 days of the
  merge.

A window's score is written once it is known: as soon as the change
merged (or was reverted, or started again), else once the window has
passed. Each score is keyed (`key`), so the broker writes it again in
place rather than twice (`POST /v1/traces/scores`, broker/tracesread.py).
A score names a work run (GitHub's run id) and never a trace: the broker
names the trace from the run and its own business, so a business can only
score its own runs. Standard library only.
"""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timedelta, timezone

__all__ = ["compute", "pack", "unpack", "reverts_of", "NAMES", "WINDOWS", "MAX_SCORES"]

WINDOWS = (7, 30)
NAMES = {"review_verdict": "CATEGORICAL", "merged_hours": "NUMERIC",
         **{f"{what}_{days}d": "BOOLEAN" for what in ("merged", "reverted", "fixed_again") for days in WINDOWS}}
VERDICTS = ("approve", "reject", "error")
MAX_SCORES = 2000
LOOK_BACK_DAYS = 37           # labellings and merges this recent are scored (a 30-day window, and a week to see it close)
_REVERTS_PR = re.compile(r"\bReverts\s+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)#([0-9]{1,7})\b")
_REVERTS_SHA = re.compile(r"\bThis reverts commit ([0-9a-f]{40})\b")


def reverts_of(items: list, org: str) -> dict:
    """{(repo, pr) or sha: when it was reverted} from GitHub's search answer
    for merged pull requests that revert something (their titles and bodies
    are read for the reference only)."""
    out: dict = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        at = _time((item.get("pull_request") or {}).get("merged_at") or item.get("closed_at"))
        if at is None:
            continue
        body = str(item.get("body") or "")[:20000]
        for owner, repo, number in _REVERTS_PR.findall(body):
            if owner.lower() == org.lower():
                key = (repo, int(number))
                out[key] = min(out.get(key, at), at)
        for sha in _REVERTS_SHA.findall(body):
            out[sha] = min(out.get(sha, at), at)
    return out


def _time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    try:
        return datetime.strptime(str(value or ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _score(run: int, name: str, value, key: str, facts: dict) -> dict:
    return {"run": int(run), "name": name, "value": value, "key": key[:80], **facts}


def compute(run_entries: list, merged: list, reviews: list, reverts: dict, now: datetime) -> list:
    """The scores known now. `run_entries`: markers.run_entries of the Runs
    ledger; `merged`: markers.merged_entries; `reviews`: markers.ledger_entries
    of the Reviews ledger; `reverts`: `reverts_of`."""
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=LOOK_BACK_DAYS + max(WINDOWS))
    starts = [e for e in run_entries if e.get("kind") == "start" and e.get("at") and e["at"] >= since]
    dispatched = [e for e in run_entries if e.get("kind") == "dispatched" and e.get("work") and e.get("at")]
    # The writer of each work run, from its start line and the line that named the run.
    writer: dict = {}
    for d in dispatched:
        start = next((s for s in reversed(starts) if (s["repo"], s["issue"], s["epoch"]) == (d["repo"], d["issue"], d["epoch"]) and s["at"] <= d["at"]), None)
        if start is not None:
            writer[d["work"]] = {"family": start.get("family") or "claude", "model": start.get("model") or "", "ticket": f"{d['repo']}#{d['issue']}"}

    def facts(run: int, repo: str, issue: int) -> dict:
        return writer.get(run) or {"family": "", "model": "", "ticket": f"{repo}#{issue}"}

    out: list = []
    for review in reviews:
        run, verdict = int(getattr(review, "run", 0) or 0), (getattr(review, "verdict", "") or ("error" if getattr(review, "error", "") else ""))
        at = getattr(review, "at", None)
        if run and verdict in VERDICTS and at is not None and at >= now - timedelta(days=LOOK_BACK_DAYS):
            out.append(_score(run, "review_verdict", verdict, f"{str(getattr(review, 'sha', ''))[:12]}:{getattr(review, 'round', 0)}",
                              facts(run, review.repo, int(review.issue))))

    labellings: dict = {}
    for s in starts:
        labellings.setdefault((s["repo"], s["issue"], s["epoch"]), s)
    for (repo, issue, epoch), first in labellings.items():
        if first["at"] < now - timedelta(days=LOOK_BACK_DAYS):
            continue
        change = next((m for m in sorted(merged, key=lambda m: m["at"] or now) if m["repo"] == repo and m["issue"] == issue and m.get("at")
                       and m["at"] >= first["at"]), None)
        runs = [d["work"] for d in dispatched if (d["repo"], d["issue"], d["epoch"]) == (repo, issue, epoch)]
        run = (change or {}).get("work") or (runs[-1] if runs else 0)
        if not run:
            continue
        key = f"{repo}#{issue}@{epoch}"
        for days in WINDOWS:
            ends = first["at"] + timedelta(days=days)
            if change is not None and change["at"] <= ends:
                out.append(_score(run, f"merged_{days}d", True, key, facts(run, repo, issue)))
            elif now >= ends:
                out.append(_score(run, f"merged_{days}d", False, key, facts(run, repo, issue)))
        if change is None or not change.get("work"):
            continue
        out.append(_score(run, "merged_hours", round((change["at"] - first["at"]).total_seconds() / 3600, 1), key, facts(run, repo, issue)))
        reverted = min((at for at in (reverts.get((repo, change["pr"])), reverts.get(change["sha"])) if at is not None), default=None)
        again = min((s["at"] for s in run_entries if s.get("kind") == "start" and s["repo"] == repo and s["issue"] == issue
                     and s["epoch"] != epoch and s.get("at") and s["at"] > change["at"]), default=None)
        for days in WINDOWS:
            ends = change["at"] + timedelta(days=days)
            for name, when in (("reverted", reverted), ("fixed_again", again)):
                if when is not None and when <= ends:
                    out.append(_score(run, f"{name}_{days}d", True, key, facts(run, repo, issue)))
                elif now >= ends:
                    out.append(_score(run, f"{name}_{days}d", False, key, facts(run, repo, issue)))
    return out[-MAX_SCORES:]


def pack(scores: list) -> str:
    """The prepare job's output (base64 JSON), for the observe job to send."""
    return base64.b64encode(json.dumps({"schema": 1, "scores": scores}, separators=(",", ":")).encode()).decode("ascii") if scores else ""


def unpack(text: str) -> list:
    if not text or len(text) > 2 * 1024 * 1024:
        return []
    try:
        data = json.loads(base64.b64decode(text.encode("ascii"), validate=True).decode("utf-8"))
    except (ValueError, UnicodeError):
        return []
    scores = data.get("scores") if isinstance(data, dict) and data.get("schema") == 1 else None
    return [s for s in scores if isinstance(s, dict)][:MAX_SCORES] if isinstance(scores, list) else []
