"""Project health: the half of the project keeper that code decides
(docs/schedules.md, "The project keeper"; docs/projects.md).

Three steps, each its own function so the tests drive them with fixtures:

    fetch(gh, org, repo, branch, now, cache)    what GitHub holds beyond the snapshot: the dependency
                                                files at the root and when each last changed, the
                                                workflows' pinned actions against each action's latest
                                                release, TODO/FIXME counts, when the docs last changed,
                                                and the commits since the latest release
    assess(project, snapshot, facts, now)       one health record: CI state and flaky workflows, open
                                                bugs and their ages, days since the release, dependency
                                                age, debt, docs lag; and per check the project's
                                                `healthy` list names: ok, attention or unknown
    line(record) / table(records) / block(...)  the health line for people, the digest's table, and
                                                the machine block the tick reads (metadata only)
    files(gh, org, repo, branch)                the project's file list on its default branch
                                                (`_projectfiles.json`), said complete or not and why
    unverified(raw, listings)                   the digest's notes for a keeper proposal's declared
                                                paths that list does not hold, or could not check

The model never decides a number here: it reads the records (`_projects.json`
in its snapshot) and writes the judgement and the proposals. A fetch that
fails leaves its part `unknown`, never a guess.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from datetime import datetime, timezone

from . import globs, markers, policy as policies, prompts
from .github import GitHubError

__all__ = ["FILE", "FILES", "MAX_FILES", "files", "write_files", "read_files", "unverified", "fetch", "assess", "line", "table", "block", "blocks", "summary", "MANIFESTS", "THRESHOLDS", "authors", "evidence_source", "OWN", "OUTSIDER", "UNKNOWN"]

FILE = "_projects.json"
# Each covered project's file list, beside FILE: the keeper names exact paths
# from it, and the file job checks a proposal's declared paths against it.
FILES = "_projectfiles.json"
# At most this many paths of one project are kept (sorted); a longer list is
# said cut, so a path it lacks is unchecked, never "not there".
MAX_FILES = 20_000
BLOCK = "agent-project-health"
# Dependency files read at a repository's root, by ecosystem.
MANIFESTS = ("go.mod", "Cargo.toml", "Cargo.lock", "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "pubspec.yaml",
             "pubspec.lock", "pyproject.toml", "uv.lock", "poetry.lock", "requirements.txt", "Gemfile", "Gemfile.lock", "Chart.yaml", "Dockerfile")
DOCS = ("README.md", "docs", "manual")
THRESHOLDS = {
    "bug_untriaged_days": 14,     # an open bug older than this with nobody assigned is untriaged
    "deps_stale_days": 180,       # a dependency file unchanged this long is stale
    "docs_lag_days": 30,          # docs last changed this long before the code did
    "actions_behind_majors": 1,   # a pinned action this many majors behind its latest release
}
MAX_WORKFLOWS = 15
MAX_MANIFESTS = 8
MAX_COMMITS = 10
_USES = re.compile(r"^[ \t]*-?[ \t]*uses:[ \t]*['\"]?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/[^@\s'\"]*)?@([^\s'\"#]+)['\"]?[ \t]*(?:#[ \t]*(\S+))?", re.M)
_MAJOR = re.compile(r"^v?(\d{1,4})(?:\.|$)")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_GO = re.compile(r"^go\s+(\d+\.\d+(?:\.\d+)?)\s*$", re.M)


def _days(then: str | None, now: datetime) -> int | None:
    at = markers.parse_time(then) if then else None
    return None if at is None else max(0, (now - at).days)


def _major(ref: str) -> int | None:
    found = _MAJOR.match(ref or "")
    return int(found.group(1)) if found else None


def _commit_date(gh, org: str, name: str, branch: str, path: str | None = None) -> str | None:
    params = {"sha": branch, "per_page": 1}
    if path:
        params["path"] = path
    # Not `gh.get(..., path=...)`: the client's own first argument is `path`.
    page = gh.request("GET", f"repos/{org}/{name}/commits", params) or []
    if not page:
        return None
    commit = (page[0] or {}).get("commit") or {}
    return ((commit.get("committer") or {}).get("date")) or ((commit.get("author") or {}).get("date"))


def actions_in(text: str) -> list[dict]:
    """The `uses:` of a workflow: [{action, ref, pinned, major}], skipping
    local actions and containers. A commit pin's major comes from its
    trailing `# vN` comment when there is one."""
    out = []
    for action, ref, comment in _USES.findall(text or ""):
        pinned = bool(_SHA.match(ref))
        out.append({"action": action, "ref": ref[:40], "pinned": pinned, "major": _major(comment) if pinned else _major(ref)})
    return out


def fetch(gh, org: str, name: str, branch: str, now: datetime, cache: dict | None = None) -> dict:
    """What the keeper needs that the snapshot does not hold. `cache` keeps
    each action's latest release across repositories of one run. Every
    part that cannot be fetched is named in `could_not_fetch`."""
    cache = {} if cache is None else cache
    facts: dict = {"could_not_fetch": []}

    def attempt(key: str, work, default=None):
        try:
            facts[key] = work()
        except Exception as error:  # noqa: BLE001 - a part that fails is said, never fatal
            facts[key] = default
            facts["could_not_fetch"].append(f"{key}: {type(error).__name__} {str(getattr(error, 'status', '') or '')}".strip())

    attempt("head_at", lambda: _commit_date(gh, org, name, branch))
    root = []
    attempt("_root", lambda: gh.get(f"repos/{org}/{name}/contents", ref=branch) or [], [])
    root = [entry.get("name") for entry in facts.pop("_root") or [] if isinstance(entry, dict)]

    manifests = []
    for path in [m for m in MANIFESTS if m in root][:MAX_MANIFESTS]:
        entry = {"path": path, "url": f"https://github.com/{org}/{name}/blob/{branch}/{path}"}
        try:
            entry["changed_at"] = _commit_date(gh, org, name, branch, path)
        except Exception as error:  # noqa: BLE001
            facts["could_not_fetch"].append(f"history of {path}: {type(error).__name__}")
        if path == "go.mod":
            try:
                text, _sha = gh.file_text(org, name, path, branch)
                found = _GO.search(text or "")
                entry["go"] = found.group(1) if found else None
                entry["requires"] = len(re.findall(r"^\s+[A-Za-z0-9.-]+\.[a-z]{2,}/\S+\s+v\S+", text or "", re.M))
            except Exception as error:  # noqa: BLE001
                facts["could_not_fetch"].append(f"go.mod: {type(error).__name__}")
        manifests.append(entry)
    facts["manifests"] = manifests

    actions: dict[str, dict] = {}
    try:
        listing = gh.get(f"repos/{org}/{name}/contents/.github/workflows", ref=branch) or []
    except Exception as error:  # noqa: BLE001
        listing = []
        if getattr(error, "status", None) != 404:
            facts["could_not_fetch"].append(f"workflows: {type(error).__name__}")
    for entry in [e for e in listing if isinstance(e, dict) and str(e.get("name", "")).endswith((".yml", ".yaml"))][:MAX_WORKFLOWS]:
        try:
            text, _sha = gh.file_text(org, name, f".github/workflows/{entry['name']}", branch)
        except Exception as error:  # noqa: BLE001
            facts["could_not_fetch"].append(f"workflow {entry.get('name')}: {type(error).__name__}")
            continue
        for use in actions_in(text or ""):
            known = actions.setdefault(use["action"], {**use, "files": []})
            if entry["name"] not in known["files"]:
                known["files"].append(entry["name"])
            if use["major"] is not None and (known["major"] is None or use["major"] < known["major"]):
                known["major"], known["ref"], known["pinned"] = use["major"], use["ref"], use["pinned"]
    for action, use in actions.items():
        if action not in cache:
            try:
                latest = gh.get(f"repos/{action}/releases/latest") or {}
                cache[action] = {"tag": latest.get("tag_name"), "major": _major(latest.get("tag_name") or "")}
            except Exception:  # noqa: BLE001 - no releases, or not readable: unknown
                cache[action] = {"tag": None, "major": None}
        use["latest"], use["latest_major"] = cache[action]["tag"], cache[action]["major"]
    facts["actions"] = sorted(actions.values(), key=lambda a: a["action"])

    debt = {}
    for word in ("TODO", "FIXME"):
        try:
            debt[word.lower()] = int((gh.get("search/code", q=f"{word} repo:{org}/{name}") or {}).get("total_count"))
        except Exception:  # noqa: BLE001 - code search is not always answered: unknown
            debt[word.lower()] = None
    facts["debt"] = debt

    docs_at = []
    for path in [d for d in DOCS if d in root]:
        try:
            when = _commit_date(gh, org, name, branch, path)
            if when:
                docs_at.append(when)
        except Exception as error:  # noqa: BLE001
            facts["could_not_fetch"].append(f"history of {path}: {type(error).__name__}")
    facts["docs"] = {"paths": [d for d in DOCS if d in root], "changed_at": max(docs_at) if docs_at else None}
    return facts


def unreleased(gh, org: str, name: str, tag: str, branch: str) -> dict:
    """Commits on the default branch since a release tag: how many, and the
    first lines of the newest few (the compare API)."""
    data = gh.get(f"repos/{org}/{name}/compare/{tag}...{branch}") or {}
    commits = data.get("commits") or []
    return {"ahead_by": data.get("ahead_by"), "url": data.get("html_url"),
            "commits": [{"sha": (c.get("sha") or "")[:12], "title": ((c.get("commit") or {}).get("message") or "").splitlines()[0][:100] if (c.get("commit") or {}).get("message") else ""}
                        for c in commits[-MAX_COMMITS:]]}


def _ci(runs: list[dict]) -> dict:
    latest: dict[str, dict] = {}
    by_workflow: dict[str, list[dict]] = {}
    for run in runs:
        workflow = run.get("workflow") or "?"
        by_workflow.setdefault(workflow, []).append(run)
        if run.get("status") == "completed" and workflow not in latest:
            latest[workflow] = run
    if not runs:
        return {"state": "none", "failing": [], "flaky": [], "latest_at": None}
    failing = sorted(w for w, r in latest.items() if r.get("conclusion") in ("failure", "timed_out", "startup_failure"))
    flaky = []
    for workflow, items in by_workflow.items():
        done = [r for r in items if r.get("status") == "completed" and r.get("conclusion") in ("success", "failure")][:10]
        by_sha: dict[str, set] = {}
        for run in done:
            by_sha.setdefault(run.get("head_sha") or "", set()).add(run.get("conclusion"))
        flips = sum(1 for a, b in zip(done, done[1:]) if a.get("conclusion") != b.get("conclusion"))
        if any(len(c) > 1 for c in by_sha.values()) or any((r.get("attempt") or 1) > 1 and r.get("conclusion") == "success" for r in done) or flips >= 3:
            flaky.append(workflow)
    running = not latest and any(r.get("status") != "completed" for r in runs)
    state = "red" if failing else ("running" if running else "green")
    return {"state": state, "failing": failing, "flaky": sorted(flaky), "latest_at": runs[0].get("created_at"),
            "url": next((r.get("url") for r in runs if r.get("workflow") in failing), None) or runs[0].get("url")}


def assess(project, snapshot: dict, facts: dict, now: datetime) -> dict:
    """One project's health record. `project`: its registry entry
    (agentlib/projects.Project). `snapshot`: its `<repository>.json` of the
    schedule's snapshot. `facts`: `fetch`'s answer, with `unreleased` when
    it has a release."""
    t = THRESHOLDS
    issues = snapshot.get("open_issues") or []
    pulls = snapshot.get("open_pull_requests") or []
    bugs = [i for i in issues if any("bug" in str(label).lower() for label in i.get("labels") or [])]
    ages = [d for d in (_days(i.get("created_at"), now) for i in issues) if d is not None]
    bug_ages = [(_days(i.get("created_at"), now) or 0, i) for i in bugs]
    untriaged = [i for age, i in bug_ages if age > t["bug_untriaged_days"] and not i.get("assignees")]
    releases = snapshot.get("releases") or []
    release = releases[0] if releases else None
    later = facts.get("unreleased") or {}
    ci = _ci(snapshot.get("default_branch_runs") or [])
    manifests = [{"path": m["path"], "days_since_change": _days(m.get("changed_at"), now), "url": m.get("url"),
                  **({"go": m["go"]} if m.get("go") else {})} for m in facts.get("manifests") or []]
    behind = [{"action": a["action"], "used": a.get("ref") if not a.get("pinned") else f"{a.get('major')} (pinned)", "latest": a.get("latest")}
              for a in facts.get("actions") or []
              if a.get("major") is not None and a.get("latest_major") is not None and a["latest_major"] - a["major"] >= t["actions_behind_majors"]]
    unpinned = [a["action"] for a in facts.get("actions") or [] if not a.get("pinned")]
    docs_at, head_at = (facts.get("docs") or {}).get("changed_at"), facts.get("head_at")
    docs_lag = None
    if docs_at and head_at:
        a, b = markers.parse_time(docs_at), markers.parse_time(head_at)
        docs_lag = max(0, (b - a).days) if a and b else None
    merged = [i for i in snapshot.get(next((k for k in snapshot if k.startswith("closed_in_last_")), "closed"), []) or [] if i.get("merged_at")]
    merged_since_docs = len([i for i in merged if docs_at and (i.get("merged_at") or "") > docs_at])
    record = {
        "project": project.name if project else snapshot.get("repository"),
        "status": project.status if project else "unlisted",
        "visibility": snapshot.get("visibility"),
        "listed_visibility": project.visibility if project else None,
        "checked_at": markers.iso(now),
        "ci": ci,
        "bugs": {"open": len(bugs), "untriaged": len(untriaged), "oldest_days": max([a for a, _ in bug_ages], default=None),
                 "untriaged_refs": [f"{snapshot.get('repository')}#{i.get('number')}" for i in untriaged][:10]},
        "issues": {"open": (snapshot.get("open_counts") or {}).get("issues", len(issues)), "oldest_days": max(ages, default=None),
                   "pull_requests": (snapshot.get("open_counts") or {}).get("pull_requests", len(pulls)),
                   "oldest_pr_days": max([d for d in (_days(p.get("created_at"), now) for p in pulls) if d is not None], default=None)},
        "release": {"tag": (release or {}).get("tag"), "at": (release or {}).get("published_at"), "url": (release or {}).get("url"),
                    "days_since": _days((release or {}).get("published_at"), now), "unreleased_commits": later.get("ahead_by"),
                    "compare_url": later.get("url"), "commits": later.get("commits") or []},
        "deps": {"manifests": manifests, "actions_behind": behind, "unpinned_actions": len(unpinned)},
        "debt": facts.get("debt") or {"todo": None, "fixme": None},
        "docs": {"paths": (facts.get("docs") or {}).get("paths") or [], "changed_at": docs_at, "days_behind_code": docs_lag,
                 "merged_since_docs": merged_since_docs},
        "could_not_fetch": (snapshot.get("could_not_fetch") or []) + (facts.get("could_not_fetch") or []),
    }
    checks = {}
    for check in (project.healthy if project else ()):
        checks[check] = _check(check, record, project)
    record["checks"] = checks
    states = set(checks.values())
    record["overall"] = "attention" if "attention" in states else ("unknown" if "unknown" in states or not checks else "healthy")
    return record


def _check(check: str, record: dict, project) -> str:
    t = THRESHOLDS
    if check == "ci-green":
        return {"green": "ok", "red": "attention", "none": "attention"}.get(record["ci"]["state"], "unknown")
    if check == "bugs-triaged":
        return "attention" if record["bugs"]["untriaged"] else "ok"
    if check == "deps-current":
        stale = [m for m in record["deps"]["manifests"] if (m.get("days_since_change") or 0) > t["deps_stale_days"]]
        if record["deps"]["actions_behind"] or stale:
            return "attention"
        return "ok" if record["deps"]["manifests"] or record["deps"]["actions_behind"] == [] else "unknown"
    if check == "docs-match":
        lag = record["docs"]["days_behind_code"]
        if lag is None:
            return "attention" if not record["docs"]["paths"] else "unknown"
        return "attention" if lag > t["docs_lag_days"] else "ok"
    if check == "release-cadence":
        days, ahead = record["release"]["days_since"], record["release"]["unreleased_commits"]
        if days is None:
            return "attention"
        if days > project.release_every_days and (ahead or 0) > 0:
            return "attention"
        return "ok"
    return "unknown"


def line(record: dict) -> str:
    """The health line for people: one line per project."""
    ci = record["ci"]
    parts = [f"CI {ci['state']}" + (f" ({', '.join(ci['failing'])} failing)" if ci["failing"] else "") + (f", flaky: {', '.join(ci['flaky'])}" if ci["flaky"] else "")]
    bugs = record["bugs"]
    parts.append(f"bugs {bugs['open']} open" + (f", {bugs['untriaged']} untriaged" if bugs["untriaged"] else ""))
    rel = record["release"]
    if rel["tag"]:
        parts.append(f"release {rel['tag']} {rel['days_since']} days ago" + (f", {rel['unreleased_commits']} unreleased commits" if rel["unreleased_commits"] else ""))
    behind = record["deps"]["actions_behind"]
    if behind:
        parts.append(f"{len(behind)} action(s) a major behind")
    stale = [m["path"] for m in record["deps"]["manifests"] if (m.get("days_since_change") or 0) > THRESHOLDS["deps_stale_days"]]
    if stale:
        parts.append("stale: " + ", ".join(stale))
    go = next((m["go"] for m in record["deps"]["manifests"] if m.get("go")), None)
    if go:
        parts.append(f"go {go}")
    lag = record["docs"]["days_behind_code"]
    if lag is not None:
        parts.append(f"docs {lag} days behind code")
    debt = record["debt"]
    if debt.get("todo") is not None or debt.get("fixme") is not None:
        parts.append(f"TODO/FIXME {debt.get('todo') if debt.get('todo') is not None else '?'}/{debt.get('fixme') if debt.get('fixme') is not None else '?'}")
    words = {"healthy": "healthy", "attention": "needs attention", "unknown": "unknown"}[record["overall"]]
    return f"{record['project']}: {words} · " + " · ".join(parts)


def table(records: list[dict]) -> str:
    """The digest's health section: the checks per project and the line."""
    if not records:
        return ""
    rows = ["| Project | Overall | Checks | Health line |", "| --- | --- | --- | --- |"]
    marks = {"ok": "ok", "attention": "attention", "unknown": "?"}
    for record in records:
        checks = ", ".join(f"{name} {marks[state]}" for name, state in record["checks"].items()) or "none listed"
        rows.append(f"| {record['project']} | {record['overall']} | {checks} | {line(record).split(' · ', 1)[-1]} |")
    return "## Health (computed by code)\n\n" + "\n".join(rows) + "\n"


def summary(record: dict, docs_gaps: int = 0) -> dict:
    """What leaves the digest for the session store: metadata only, never a
    title, a commit message or any text a person wrote."""
    return {
        "project": record["project"], "status": record["status"], "overall": record["overall"], "ci": record["ci"]["state"],
        "open_bugs": record["bugs"]["open"], "untriaged_bugs": record["bugs"]["untriaged"],
        "days_since_release": record["release"]["days_since"], "unreleased_commits": record["release"]["unreleased_commits"],
        "docs_gaps": int(docs_gaps), "checked_at": record["checked_at"],
        "checks": {name: state for name, state in record["checks"].items()},
    }


def block(schedule_id: str, run: int, summaries: list[dict]) -> str:
    """The machine block the tick reads from the digest (written by the file
    job, after the model's text was neutralised, like the tracker request)."""
    payload = json.dumps({"schedule": schedule_id, "run": int(run), "projects": summaries}, separators=(",", ":"), ensure_ascii=True)
    # No `--` inside an HTML comment: JSON's own escape keeps it the same value.
    payload = payload.replace("--", "-\\u002d")
    return f"<!-- {BLOCK} {payload} -->"


_BLOCK_RE = re.compile(r"<!-- " + BLOCK + r" (\{.*?\}) -->")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_STATES = ("ok", "attention", "unknown")


def blocks(body: str) -> list[dict]:
    """The health summaries of one digest's machine blocks, each checked
    strictly; anything of another shape is left out."""
    out = []
    for found in _BLOCK_RE.finditer(body or ""):
        try:
            data = json.loads(found.group(1))
        except ValueError:
            continue
        for item in (data.get("projects") or []) if isinstance(data, dict) else []:
            clean = _summary_shape(item)
            if clean:
                out.append({**clean, "schedule": str(data.get("schedule") or "")[:50], "run": data.get("run") if isinstance(data.get("run"), int) else None})
    return out


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 1_000_000 else None


def _summary_shape(item) -> dict | None:
    if not isinstance(item, dict) or not isinstance(item.get("project"), str) or not _NAME.match(item["project"]):
        return None
    if item.get("overall") not in ("healthy", "attention", "unknown") or item.get("ci") not in ("green", "red", "none", "running"):
        return None
    at = markers.parse_time(item.get("checked_at")) if isinstance(item.get("checked_at"), str) else None
    if at is None:
        return None
    checks = item.get("checks") if isinstance(item.get("checks"), dict) else {}
    return {
        "project": item["project"], "status": str(item.get("status") or "")[:20], "overall": item["overall"], "ci": item["ci"],
        "open_bugs": _count(item.get("open_bugs")), "untriaged_bugs": _count(item.get("untriaged_bugs")),
        "days_since_release": _count(item.get("days_since_release")), "unreleased_commits": _count(item.get("unreleased_commits")),
        "docs_gaps": _count(item.get("docs_gaps")) or 0, "checked_at": markers.iso(at.astimezone(timezone.utc)),
        "checks": {str(k)[:20]: v for k, v in list(checks.items())[:5] if v in _STATES},
    }


def newest(digests: list[dict]) -> list[dict]:
    """Each project's newest summary across digests (each {body, created_at}),
    the newest `checked_at` winning: the rota covers a few projects a day, so
    the week's digests together hold every project."""
    best: dict[str, dict] = {}
    for digest in digests:
        for item in blocks(digest.get("body") or ""):
            key = item["project"].lower()
            if key not in best or item["checked_at"] > best[key]["checked_at"]:
                best[key] = item
    return [best[k] for k in sorted(best)]


# ------------------------------------------------------- where evidence comes from

OWN, OUTSIDER, UNKNOWN = "own", "outsider", "unknown"
_ISSUE_REF = re.compile(r"^(?:[A-Za-z0-9._-]+/)?([A-Za-z0-9._-]+)#([1-9][0-9]{0,9})$")
_PATH_REF = re.compile(r"^[A-Za-z0-9._/+-]+:[0-9]+(?:-[0-9]+)?$")


def authors(items: list[dict], bots: tuple[str, ...], cfg) -> dict:
    """{"own": [numbers], "outsider": [numbers]}: the issues and pull
    requests of one repository (as the API lists them), by who opened them.
    Own: a member's (config.py `opened_by_ours`), or one of the system's bots."""
    own, other = set(), set()
    for item in items or []:
        number = item.get("number")
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        login = ((item.get("user") or {}).get("login")) or ""
        (own if cfg.opened_by_ours(item) or login in bots else other).add(number)
    return {"own": sorted(own), "outsider": sorted(other - own)}


def evidence_source(evidence, org: str, projects: dict) -> tuple[str, str]:
    """Where a proposal's evidence comes from, decided by code: (OWN,
    OUTSIDER or UNKNOWN, a short reason). `projects`: each covered project's
    name (lower case) -> its `authors` record.

      * own: every entry is the business's own code, CI, dependency files or
        docs (a `path:line`; an address of this organisation's repository:
        a file, a tree, a workflow run, a commit, a compare, a release), or an
        issue or pull request a member or the system's bot opened;
      * outsider: some entry is an issue or pull request someone outside the
        organisation opened (their words, which a self-started change must
        never rest on);
      * unknown: anything else (another site, a repository not covered
        today, an issue the snapshot does not hold). Treated like outsider:
        a person reads it first."""
    entries = [evidence] if isinstance(evidence, str) else list(evidence or [])
    if not entries:
        return UNKNOWN, "no evidence"
    verdicts = []
    prefix = f"https://github.com/{org}/".lower()
    for raw in entries:
        entry = str(raw).strip()
        ref = _ISSUE_REF.match(entry)
        if entry.lower().startswith(prefix):
            rest = entry[len(prefix):].split("?")[0].split("#")[0].strip("/").split("/")
            repo = rest[0].lower() if rest else ""
            if repo not in projects:
                verdicts.append((UNKNOWN, f"{entry}: not a repository covered today"))
            elif len(rest) >= 3 and rest[1] in ("issues", "pull") and rest[2].isdigit():
                verdicts.append(_by_author(projects[repo], int(rest[2]), entry))
            elif len(rest) >= 2 and rest[1] in ("blob", "tree", "actions", "commit", "commits", "compare", "releases"):
                verdicts.append((OWN, ""))
            else:
                verdicts.append((UNKNOWN, f"{entry}: not a file, run, commit, compare or release"))
        elif ref:
            repo = ref.group(1).lower()
            verdicts.append(_by_author(projects[repo], int(ref.group(2)), entry) if repo in projects
                            else (UNKNOWN, f"{entry}: not a repository covered today"))
        elif _PATH_REF.match(entry) and not entry.lower().startswith(("http:", "https:")):
            verdicts.append((OWN, ""))
        else:
            verdicts.append((UNKNOWN, f"{entry}: not something of ours code can place"))
    for kind in (OUTSIDER, UNKNOWN):
        reasons = [why for verdict, why in verdicts if verdict == kind]
        if reasons:
            return kind, reasons[0][:200]
    return OWN, ""


def _by_author(record: dict, number: int, entry: str) -> tuple[str, str]:
    if number in (record.get("own") or []):
        return OWN, ""
    if number in (record.get("outsider") or []):
        return OUTSIDER, f"{entry}: opened by someone outside the organisation"
    return UNKNOWN, f"{entry}: not in today's snapshot"


def files(gh, org: str, name: str, branch: str) -> dict:
    """One project's file list at `branch`, from GitHub's recursive tree
    (GET /repos/{owner}/{repo}/git/trees/{tree_sha}?recursive=1; a branch
    name is a valid tree_sha): {project, branch, complete, why, paths}.
    `paths` holds its files and submodules (folders follow from them),
    sorted, at most MAX_FILES. `complete` is True only for a tree that came
    back whole: one GitHub cut short (`truncated` anything but false; it
    cuts at 100,000 entries or 7 MB), one over MAX_FILES, one that could not
    be read or came back out of shape says why in `why`, so the file job
    says such a project's paths are unchecked rather than missing."""
    record = {"project": name, "branch": branch, "complete": False, "why": "", "paths": []}
    try:
        data = gh.get(f"repos/{org}/{name}/git/trees/{urllib.parse.quote(branch)}", recursive="1")
    except (GitHubError, OSError) as error:
        status = getattr(error, "status", "") or ""
        record["why"] = f"could not be read ({type(error).__name__}{f' {status}' if status else ''})"
        return record
    rows = data.get("tree") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        record["why"] = "came back out of shape"
        return record
    paths = sorted({row["path"] for row in rows
                    if isinstance(row, dict) and row.get("type") in ("blob", "commit") and isinstance(row.get("path"), str) and row["path"]})
    record["paths"] = paths[:MAX_FILES]
    if data.get("truncated") is not False:
        record["why"] = "was cut short by GitHub"
    elif len(paths) > MAX_FILES:
        record["why"] = f"holds {len(paths):,} files, of which the first {MAX_FILES:,} were kept"
    else:
        record["complete"] = True
    return record


def write_files(records: list[dict], dest: str) -> None:
    """`_projectfiles.json` in the snapshot folder `dest`, and its line in
    the folder's index.md."""
    with open(os.path.join(dest, FILES), "w", encoding="utf-8") as handle:
        json.dump({"schema": 1, "max_files": MAX_FILES, "projects": records}, handle, indent=1)
    with open(os.path.join(dest, "index.md"), "a", encoding="utf-8") as handle:
        handle.write(
            f"\n## `{FILES}`\n\nToday's projects' files on their default branches (`paths`, sorted; folders follow from them). "
            "A proposal's `paths` name files from here, or a new file the change adds beside them. `complete` is false, with `why`, "
            "for a list GitHub cut short, one over the cap, or one that could not be read.\n"
        )


def read_files(folder: str) -> dict | None:
    """{project name, lower case: its record} from `_projectfiles.json` in
    `folder`, or None when there is none or it does not read as one. A
    record out of shape is left out (its project then reads as unlisted)."""
    try:
        with open(os.path.join(folder, FILES), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
        return None
    out = {}
    for record in data["projects"]:
        if (isinstance(record, dict) and isinstance(record.get("project"), str) and isinstance(record.get("complete"), bool)
                and isinstance(record.get("paths"), list) and all(isinstance(p, str) for p in record["paths"])):
            out[record["project"].lower()] = {**record, "why": str(record.get("why") or "")}
    return out


def _listed(path: str, held: set, folders: set) -> bool:
    if "*" in path or "?" in path:
        return any(globs.match(path, name) for name in held)
    return path in held or path in folders


def _folders(paths) -> set:
    out = set()
    for path in paths:
        parts = path.split("/")[:-1]
        out.update("/".join(parts[:n]) for n in range(1, len(parts) + 1))
    return out


def unverified(raw: list, listings: dict | None) -> list[str]:
    """The digest's notes for a project keeper's proposals' declared paths,
    checked against `listings` (read_files; None: no list reached the file
    job). A path the list holds (a file, a folder of its files, or a glob
    that matches one) says nothing. One a complete list lacks is named as
    not on the project's default branch: a file the change adds, or a
    wrong path. One whose project has no complete list is named as
    unchecked, with why. Only declared paths of the shape a ticket carries
    are read (policy.path_ok, at most policy.MAX_PATHS): a proposal whose
    paths the ticket shape would drop is a pathless one, held before this.
    It decides nothing: every proposal goes on as it would have, and no
    repository is read here."""
    notes = []
    for entry in raw or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("title"), str) or not isinstance(entry.get("repo"), str):
            continue
        paths = entry.get("paths")
        if (not isinstance(paths, list) or not paths or len(paths) > policies.MAX_PATHS or len(set(paths)) != len(paths)
                or not all(policies.path_ok(p) for p in paths)):
            continue
        title, repo = prompts.one_line(entry["title"], 80), prompts.one_line(entry["repo"], 100)
        record = (listings or {}).get(entry["repo"].lower())
        if record is None:
            why = "no file list reached the file job" if listings is None else f"{repo} is not among today's projects' file lists"
            notes.append(f"\"{title}\": paths not checked, as {why}: " + ", ".join(f"`{p}`" for p in paths))
            continue
        held = set(record["paths"])
        folders = _folders(held)
        left = [p for p in paths if not _listed(p, held, folders)]
        if not left:
            continue
        shown = ", ".join(f"`{p}`" for p in left)
        if record["complete"]:
            notes.append(f"\"{title}\": not on {repo}'s default branch: {shown} (a file the change adds, or a wrong path)")
        else:
            notes.append(f"\"{title}\": paths not checked, as {repo}'s file list {prompts.one_line(record['why'], 120) or 'is not complete'}: {shown}")
    return notes


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
