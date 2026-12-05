"""What each project shipped, for the session store (docs/projects.md,
"How a project ships", and docs/sessions.md, "Accounts and releases").

projects.yml says, per project, where the truth of "it reached people" is,
and only where one thing is the whole truth:

* `shipped_by: release`: a published GitHub release (never a draft; a
  prerelease is marked as one);
* `shipped_by: deploy` with `deploy_workflow`: a successful run of that
  workflow on the default branch (consecutive runs of the same commit are
  one deploy).

For each release or deploy of the last days, what it carried: the pull
requests whose merge commit lies between it and the one before (GitHub's
compare of the two), matched by merge commit, never by a title. `complete`
says whether every commit and merged pull request in between could be read.

Read by scripts/plan.py with the plan's read-only token, after the planner,
into the plan's `shipped`; the session step turns it into `release.published`
events (agentlib/storesources.py). It decides nothing, and nothing decides
by it: the planner, policy.py and start_check.py never import it.
"""

from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timedelta, timezone

from .github import GitHubError
from . import markers

__all__ = ["collect", "LIVE_DAYS", "BACKFILL_DAYS", "MAX_PER_PROJECT"]

LIVE_DAYS = 3            # a tick looks this far back (the session step's window); the store keeps each once
BACKFILL_DAYS = 60
MAX_PER_PROJECT = 30
MAX_PULL_PAGES = 5       # merged pull requests read back to the release before, 100 a page
COMPARE_COMMITS = 250    # GitHub's compare lists at most this many commits
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")


def _time(value) -> datetime | None:
    return markers.parse_time(value) if isinstance(value, str) else None


def collect(gh, org: str, registry, now: datetime, warnings: list, days: int = LIVE_DAYS, repos: dict | None = None) -> list:
    """Every release or deploy of the last `days` days of each project that
    says how it ships, oldest first per project: dicts as the session
    step sends them (see `_entry`). `repos` is the repositories the plan
    already listed, by name (their id and default branch): a project among
    them costs no read of its own."""
    if registry is None:
        return []
    since = now.astimezone(timezone.utc) - timedelta(days=days)
    out = []
    for project in registry.projects:
        if not project.shipped_by:
            continue
        try:
            repo = (repos or {}).get(project.name) or gh.repo(org, project.name) or {}
            if not isinstance(repo.get("id"), int):
                continue
            found = (_releases if project.shipped_by == "release" else _deploys)(gh, org, project, repo, since, warnings)
        except GitHubError as error:
            warnings.append(f"{project.name}: what it shipped could not be read ({error.status})")
            continue
        out.extend(found[-MAX_PER_PROJECT:])
    return out


def _merged_pulls(gh, org: str, name: str, after: datetime | None) -> tuple[dict, bool]:
    """{merge commit sha: pull request number} of the pull requests merged
    since `after` (by their last update, newest first, back to `after`), and
    whether that is all of them."""
    out, page = {}, 1
    while page <= MAX_PULL_PAGES:
        rows = gh.get(f"repos/{org}/{name}/pulls", state="closed", sort="updated", direction="desc", per_page=100, page=page) or []
        for row in rows:
            if row.get("merged_at") and row.get("merge_commit_sha") and isinstance(row.get("number"), int):
                out[row["merge_commit_sha"]] = row["number"]
        last = _time(rows[-1].get("updated_at")) if rows else None
        if len(rows) < 100 or after is None or (last is not None and last < after):
            return out, True
        page += 1
    return out, False


def _carried(gh, org: str, name: str, base: str, head: str, pulls: dict, pulls_complete: bool) -> tuple[list, int | None, bool]:
    """(the pull requests between two commits or tags, the commit count,
    whether that is all of it)."""
    found = gh.get(f"repos/{org}/{name}/compare/{urllib.parse.quote(base, safe='')}...{urllib.parse.quote(head, safe='')}") or {}
    shas = [c.get("sha") for c in found.get("commits") or [] if isinstance(c, dict)]
    total = found.get("total_commits") if isinstance(found.get("total_commits"), int) else len(shas)
    prs = sorted({pulls[s] for s in shas if s in pulls})
    return prs, total, pulls_complete and total <= len(shas) and len(shas) <= COMPARE_COMMITS


def _entry(project, repo: dict, kind: str, ident: str, name: str, url, at: datetime, sha, previous, prs: list, complete: bool, commits,
           prerelease: bool = False, workflow: str | None = None) -> dict:
    return {"repo": project.name, "repo_id": repo["id"], "kind": kind, "id": ident, "name": name[:120], "url": url if isinstance(url, str) and
            url.startswith("https://") else None, "at": markers.iso(at), "sha": sha, "previous": previous, "prerelease": prerelease,
            "where": project.shipped_where or None, "workflow": workflow, "complete": complete, "commits": commits, "prs": prs}


def _releases(gh, org: str, project, repo: dict, since: datetime, warnings: list) -> list:
    rows = gh.get(f"repos/{org}/{project.name}/releases", per_page=30) or []
    published = sorted((r for r in rows if isinstance(r, dict) and not r.get("draft") and _time(r.get("published_at")) and r.get("tag_name")),
                       key=lambda r: _time(r["published_at"]))
    out, pulls = [], None
    for n, release in enumerate(published):
        at = _time(release["published_at"])
        if at < since:
            continue
        tag = release["tag_name"]
        if not _ID.fullmatch(tag):
            warnings.append(f"{project.name}: release {tag[:40]!r} has a tag the session store cannot key; left out")
            continue
        before = published[n - 1] if n else None
        prs, commits, complete = [], None, False
        if before is not None:
            if pulls is None:
                pulls = _merged_pulls(gh, org, project.name, _time(before["published_at"]) - timedelta(days=1))
            prs, commits, complete = _carried(gh, org, project.name, before["tag_name"], tag, *pulls)
        out.append(_entry(project, repo, "release", tag, release.get("name") or tag, release.get("html_url"), at, None,
                          before["tag_name"] if before else None, prs, complete, commits, prerelease=bool(release.get("prerelease"))))
    return out


def _deploys(gh, org: str, project, repo: dict, since: datetime, warnings: list) -> list:
    branch = repo.get("default_branch") or "main"
    page = gh.get(f"repos/{org}/{project.name}/actions/workflows/{project.deploy_workflow}/runs", branch=branch, status="success", per_page=50) or {}
    runs = sorted((r for r in page.get("workflow_runs") or [] if isinstance(r, dict) and r.get("conclusion") == "success"
                   and r.get("head_branch") == branch and r.get("head_sha") and _time(r.get("updated_at"))),
                  key=lambda r: _time(r["updated_at"]))
    # Consecutive runs of one commit (an hourly redeploy) are one deploy: the first.
    kept, last = [], None
    for run in runs:
        if run["head_sha"] != last:
            kept.append(run)
            last = run["head_sha"]
    out, pulls = [], None
    for n, run in enumerate(kept):
        at = _time(run["updated_at"])
        if at < since:
            continue
        before = kept[n - 1] if n else None
        prs, commits, complete = [], None, False
        if before is not None:
            if pulls is None:
                pulls = _merged_pulls(gh, org, project.name, _time(before["updated_at"]) - timedelta(days=1))
            prs, commits, complete = _carried(gh, org, project.name, before["head_sha"], run["head_sha"], *pulls)
        out.append(_entry(project, repo, "deploy", str(run.get("id")), f"{project.deploy_workflow} on {branch}", run.get("html_url"), at,
                          run["head_sha"], before["head_sha"] if before else None, prs, complete, commits, workflow=project.deploy_workflow))
    return out
