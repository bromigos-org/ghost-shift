"""A digest's window, decided by code (docs/schedules.md, "The window").

A job with `window_days: N` summarises what happened in the last N days. The
prepare job lists it from the snapshot itself (`_week.json`): per
repository, the pull requests merged in the window, the issues closed in
it, and the issues opened in it that are still open ("open problems"),
each with its link and whether an agent made it. Nothing older than the
window, and an open issue is never shipped work. The model reads only these
lists and writes the summary; the file job renders the lists of links under
it, so no model decides what is in the window. Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

__all__ = ["compute", "render", "ghost_work", "FILE", "MAX_PER_LIST"]

FILE = "_week.json"
MAX_PER_LIST = 25        # links rendered per list in the digest
MAX_KEPT = 200           # kept in _week.json: every one of them is a source a line may cite


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def compute(repos: dict, now: datetime, days: int, bot_login: str, closed_key: str = "closed_in_last_14_days", ghost_prs=None) -> dict:
    """The window's lists from the snapshot's repository files
    ({name: data}). `ghost_prs`: {(repo, number)} of the pull requests the
    engine's own records say a ghost's work run published (`ghost_work`);
    a merge counts as the ghosts' by those records, whichever account shows
    as its author. Without them (None) nothing counts as the ghosts'."""
    ghosts = set(ghost_prs or ())
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=days)

    def inside(value) -> bool:
        moment = _time(value)
        return moment is not None and since <= moment <= now + timedelta(minutes=5)

    def entry(item: dict, repo: str = "") -> dict:
        return {"number": item.get("number"), "title": str(item.get("title") or "")[:200], "url": item.get("url"),
                "agent": (repo, item.get("number")) in ghosts}

    out = []
    for name, data in sorted(repos.items()):
        closed = data.get(closed_key) or []
        merged = [entry(i, name) for i in closed if "merged_at" in i and i.get("merged_at") and inside(i["merged_at"])]
        done = [entry(i) for i in closed if "merged_at" not in i and "draft" not in i and inside(i.get("closed_at"))]
        problems = [entry(i) for i in data.get("open_issues") or [] if inside(i.get("created_at"))]
        releases = [{"name": str(r.get("name") or r.get("tag") or "")[:100], "url": r.get("url")} for r in data.get("releases") or []
                    if isinstance(r, dict) and inside(r.get("published_at"))]
        if merged or done or problems or releases:
            out.append({"repo": name, "merged": merged[:MAX_KEPT], "merged_count": len(merged), "closed_issues": done[:MAX_KEPT],
                        "closed_issue_count": len(done), "open_problems": problems[:MAX_KEPT], "open_problem_count": len(problems),
                        "releases": releases[:20]})
    return {"since": since.strftime("%Y-%m-%d"), "until": now.strftime("%Y-%m-%d"), "days": days, "repos": out,
            "totals": {"merged": sum(r["merged_count"] for r in out), "merged_by_ghosts": sum(1 for r in out for i in r["merged"] if i["agent"]),
                       "closed_issues": sum(r["closed_issue_count"] for r in out), "open_problems": sum(r["open_problem_count"] for r in out)}}


def ghost_work(run_entries: list, pulls_by_repo: dict, issue_from_branch) -> set:
    """{(repo, number)} of the merged pull requests a ghost's work run
    published, by the engine's own records: the pull request's head branch
    names an issue (the work runs' branch), and the Runs ledger has a start
    or a hand-over of a work run for that repository and issue. A builder in
    a person's session is not a ghost, so its pull requests do not count."""
    started = {(e["repo"], e["issue"]) for e in run_entries if e.get("kind") in ("start", "handover")}
    out = set()
    for repo, pulls in pulls_by_repo.items():
        for pull in pulls or []:
            issue = issue_from_branch(((pull.get("head") or {}).get("ref")) or "")
            if pull.get("merged_at") and issue is not None and (repo, issue) in started:
                out.add((repo, pull.get("number")))
    return out


def render(week: dict) -> str:
    """The lists of links, as computed, for under the model's summary."""
    def line(item: dict) -> str:
        title = item["title"].replace("[", "(").replace("]", ")")
        return f"- [{title}]({item['url']})" + (" (ghost)" if item["agent"] else "") if item.get("url") else f"- {title}"

    lines = [f"## The window ({week['since']} to {week['until']}, listed from the snapshot)", "",
             f"{week['totals']['merged']} pull request(s) merged: {week['totals']['merged_by_ghosts']} by ghosts · "
             f"{week['totals']['merged'] - week['totals']['merged_by_ghosts']} by people and their sessions; "
             f"{week['totals']['closed_issues']} issue(s) closed, {week['totals']['open_problems']} new issue(s) still open.", ""]
    for repo in week["repos"]:
        lines.append(f"### {repo['repo']}")
        if repo["merged"]:
            lines += ["Merged:", *map(line, repo["merged"][:MAX_PER_LIST])]
            if repo["merged_count"] > MAX_PER_LIST:
                lines.append(f"- and {repo['merged_count'] - MAX_PER_LIST} more")
        if repo.get("releases"):
            lines.append("Released: " + ", ".join(f"[{r['name']}]({r['url']})" if r.get("url") else r["name"] for r in repo["releases"]))
        if repo["closed_issue_count"]:
            lines.append(f"Issues closed: {repo['closed_issue_count']}")
        if repo["open_problems"]:
            lines += ["Open problems:", *map(line, repo["open_problems"][:MAX_PER_LIST])]
        lines.append("")
    if not week["repos"]:
        lines.append("Nothing merged, closed or newly opened in the window.")
    return "\n".join(lines).rstrip() + "\n"
