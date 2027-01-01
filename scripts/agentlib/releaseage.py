"""When a commit of somebody else's action was published as a release
(docs/security.md, "A workflow file"): what workflowrule.py asks before a job
that holds something may use it on two approvals.

A release keeps its date when its tag is moved to another commit, and GitHub
does not say that a tag moved. That is how a widely used action was turned
against its users. So a date counts only where the tag cannot move (GitHub
marks the release `immutable`), or where the action is GitHub's own; there the
commit's signature must also be that old by GitHub's clock, not by the date
its writer gave it. (Taken on trust there: a tag of GitHub's own moved to
another commit that is itself old.) Everything else has no known age: the
owner's.

An image has none either: a registry repeats the date its maker wrote.

Closed: it decides who may approve. Standard library only; `get` does the
reading, so this module holds no token.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote

__all__ = ["reader"]

_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
_SHA = re.compile(r"[0-9a-f]{40}")
GITHUBS_OWN = ("actions", "github")
TAG_PAGES = 3              # of 100: an older tag than those has no known age
TAGS_MOST = 5              # one commit's tags (v4, v4.1, v4.1.2)


def _time(said) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(said).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def reader(get):
    """`released(action, commit)` for workflowrule.judge. `get(path)` answers a GitHub API path's JSON, or None when there
    is none; what it raises is no answer either. Each question is asked once."""
    known: dict = {}

    def read(path: str):
        try:
            return get(path)
        except Exception:                   # noqa: BLE001 - whatever went wrong, the age is not known
            return None

    def ask(action: str, commit: str) -> datetime | None:
        if not _REPO.fullmatch(action) or not _SHA.fullmatch(commit):
            return None
        tags: list = []
        for page in range(1, TAG_PAGES + 1):
            rows = read(f"/repos/{action}/tags?per_page=100&page={page}")
            if not isinstance(rows, list):
                return None
            tags += [str(r.get("name")) for r in rows if isinstance(r, dict) and (r.get("commit") or {}).get("sha") == commit]
            if len(rows) < 100:
                break
        out = []
        for tag in tags[:TAGS_MOST]:
            row = read(f"/repos/{action}/releases/tags/{quote(tag, safe='')}")
            if not isinstance(row, dict) or row.get("draft") is not False or row.get("prerelease") is not False or row.get("tag_name") != tag:
                continue
            times = [_time(row.get("published_at")), _time(row.get("updated_at"))]
            if row.get("immutable") is not True:
                if action.split("/")[0].lower() not in GITHUBS_OWN:
                    continue
                made = read(f"/repos/{action}/commits/{commit}")
                proof = ((made.get("commit") or {}).get("verification") or {}) if isinstance(made, dict) and made.get("sha") == commit else {}
                times.append(_time(proof.get("verified_at")) if proof.get("verified") is True else None)
            if all(times):
                out.append(max(times))
        return min(out) if out else None

    def released(action: str, commit: str) -> datetime | None:
        key = (str(action), str(commit))
        if key not in known:
            known[key] = ask(*key)
        return known[key]
    return released
