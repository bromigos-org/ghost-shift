"""The outcome candidates' queue: merged changes a later
change undid, waiting for a person before they can become reviewer replay
cases.

The replay suite's `outcome` set (agentlib/replaycases.py `outcome_cases`) holds merged changes a later one reverted, checked in by hand in
data/outcome-cases.json. That file is closed to ghosts, so only a person or a
builder adds a case to it, after a person confirmed it. This module finds the candidates a person should look at, so
the set can grow from what really broke rather than from memory:

  1. `candidates` reads the default branch's first-parent history (`commits`,
     plain git, no GitHub) for the last DAYS and keeps two kinds of change:
     - a revert: `This reverts commit <sha>` in its message (what `git revert`
       writes), or a `Reverts <owner>/<repo>#N` line (what GitHub's Revert
       button writes);
     - a fix-forward: a trailer line `Fix-forward: #N` or `Broken-by: #N`, or
       the words `fix-forward of #N` / `fix-forward for #N` in its subject.
     Each is mapped to the merged commit that introduced the defect (the
     reverted commit, or the commit whose squash subject ends in `(#N)`), and
     the candidate keeps that pull request, the one that undid it, and the
     original diff: the introducing commit against its first parent, exactly
     as it landed. One that cannot be mapped is listed apart, with why.
  2. Every candidate is pending: it is never a replay case by itself.
     `pending` leaves out those already in data/outcome-cases.json.
  3. A person confirms two things before a candidate counts: that the pull
     request really introduced the defect (attribution), and that the defect
     was visible in the change before it merged (pre-merge visibility).
     `admit` turns a candidate and that confirmation into the row for
     data/outcome-cases.json, and refuses a confirmation that lacks either,
     is a bot's, or would make a row the replay set does not take.
     `add_case` is the builder's write of that row into the file,
     scoped to that one file and that one row; a ghost's change to the file
     is still refused by the engine's guard.
  4. The Experiments job lists the pending queue in its digest (`prepare`,
     `section`), under "Outcome candidates waiting for a person".
  5. `discover` does the same across every in-scope repository of the company
     through GitHub: each one's default branch, read with the
     job's own token (`api_commits`), and each candidate checked against the
     pull requests it names before it is listed (`unverified`), so a wrong
     repository or pull request never attaches the wrong diff.

`prepare` reads the checkout it is given; `discover` reads GitHub. Standard
library only.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import tempfile

from agentlib import replaycases

__all__ = ["DAYS", "FILE", "SECTION", "commits", "candidates", "pending", "admit", "add_case", "prepare", "section",
           "api_commits", "unverified", "discover"]

# How far back the queue looks for reverts and fix-forwards.
DAYS = 90
# The Experiments job's prepared file for the queue, under its data folder.
FILE = "outcome-queue.json"
SECTION = "Outcome candidates waiting for a person"
# The most of one diff `discover` takes from GitHub: a person reads it whole, so a larger one is not listed.
MAX_DIFF_BYTES = 2_000_000
# The most pages of one repository's history `discover` reads (100 commits a page).
MAX_PAGES = 200

_SEP, _END = "\x1f", "\x1e"
_SHA = re.compile(r"[0-9a-f]{40}")
_REVERTS_COMMIT = re.compile(r"This reverts commit ([0-9a-f]{40})")
# Keep the full owner/repo qualifier (group 1) and the PR number (group 2).
_PR_REFERENCE = r"(?:([\w.-]+/[\w.-]+))?#(\d+)"
_REVERTS_PR = re.compile(rf"(?m)^Reverts\s+{_PR_REFERENCE}\s*$")
_FIX_TRAILER = re.compile(rf"(?im)^(?:fix-forward|broken-by)\s*:\s*{_PR_REFERENCE}\s*$")
_FIX_SUBJECT = re.compile(rf"(?i)\bfix-forward (?:of|for) {_PR_REFERENCE}")
# A squash merge's subject ends in "(#N)"; a merge commit's says "Merge pull request #N".
_SQUASH_PR = re.compile(r"\(#(\d+)\)\s*$")
_MERGE_PR = re.compile(r"^Merge pull request #(\d+)\b")


def _pr_of(subject: str) -> int | None:
    found = _SQUASH_PR.search(subject or "") or _MERGE_PR.match(subject or "")
    return int(found.group(1)) if found else None


def _git(repo_dir: str, *args: str) -> str:
    """git's output. A failing git raises (CalledProcessError): never read as an empty history."""
    return subprocess.run(["git", "-C", repo_dir, *args], check=True, capture_output=True, text=True).stdout


def commits(repo_dir: str, ref: str = "HEAD") -> list[dict]:
    """The first-parent history of `ref`, newest first: {sha, parents, at,
    subject, body}. All of it: candidates are picked by date in
    `candidates`, and an introducing commit may be older than its undoing."""
    out = []
    raw = _git(repo_dir, "log", "--first-parent", f"--format=%H{_SEP}%P{_SEP}%cI{_SEP}%s{_SEP}%b{_END}", ref)
    for record in raw.split(_END):
        record = record.strip("\n")
        if not record:
            continue
        sha, parents, at, subject, body = (record.split(_SEP) + [""] * 5)[:5]
        out.append({"sha": sha, "parents": parents.split(), "at": datetime.fromisoformat(at).astimezone(timezone.utc),
                    "subject": subject, "body": body})
    return out


def _diff(repo_dir: str, base: str, sha: str) -> str:
    return _git(repo_dir, "diff", "--no-color", "--no-ext-diff", base, sha)


def candidates(history: list[dict], repo: str, now: datetime, days: int = DAYS, diff_of=None,
               *, org: str = "") -> tuple[list[dict], list[dict]]:
    """(candidates, unmapped) from `history` (`commits`, newest first): each
    revert or fix-forward on it in the last `days`, mapped to the merged
    change that introduced the defect. `diff_of(base, sha)` gives the
    original diff (`_diff` on a checkout). A candidate is pending until a
    person admits it; unmapped ones say why they could not be mapped.
    Qualified PR references require a match to the configured org and repo."""
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=days)
    by_sha = {c["sha"]: c for c in history}
    by_pr: dict[int, dict] = {}
    for c in history:
        pr = _pr_of(c["subject"])
        if pr is not None and pr not in by_pr:
            by_pr[pr] = c
    found, unmapped = [], []
    qualified_repo = f"{org}/{repo}".lower() if org else ""
    for undo in history:
        if undo["at"] < since:
            continue
        text = f"{undo['subject']}\n{undo['body']}"
        reverted_sha = _REVERTS_COMMIT.search(text)
        reverted_pr = _REVERTS_PR.search(undo["body"])
        fixed_pr = _FIX_TRAILER.search(undo["body"]) or _FIX_SUBJECT.search(undo["subject"])
        elsewhere = next((m.group(1) for m in (reverted_pr, fixed_pr)
                          if m and m.group(1) and m.group(1).lower() != qualified_repo), "")
        if reverted_sha or reverted_pr or undo["subject"].startswith('Revert "'):
            how = "revert"
            # GitHub's revert subject quotes the reverted one: Revert "Title (#N)" (#M).
            quoted = re.match(r'^Revert "(.*)"', undo["subject"])
            quoted_pr = _pr_of(quoted.group(1)) if quoted else None
            # The reverted commit itself first; a squash merge's revert may name a branch commit, so then its pull request.
            origin = ((by_sha.get(reverted_sha.group(1)) if reverted_sha else None)
                      or (by_pr.get(int(reverted_pr.group(2))) if reverted_pr else None)
                      or (by_pr.get(quoted_pr) if quoted_pr is not None else None))
        elif fixed_pr:
            how, origin = "fix-forward", by_pr.get(int(fixed_pr.group(2)))
        else:
            continue
        undo_pr = _pr_of(undo["subject"])
        why = ""
        if elsewhere and not org:
            why = f"it names {elsewhere}, but no repository owner is configured"
        elif elsewhere:
            why = f"it names a pull request of another repository ({elsewhere})"
        elif origin is None:
            why = "the change it undoes is not on this branch's history"
        elif origin["sha"] == undo["sha"]:
            why = "it names itself"
        elif _pr_of(origin["subject"]) is None:
            why = "the change it undoes names no pull request"
        elif undo_pr is None:
            why = "it names no pull request of its own"
        elif not origin["parents"]:
            why = "the change it undoes is the first commit"
        elif origin["at"] > undo["at"]:
            why = "it is older than the change it undoes"
        if why:
            unmapped.append({"sha": undo["sha"], "subject": undo["subject"], "how": how, "why": why})
            continue
        base = origin["parents"][0]
        diff = diff_of(base, origin["sha"]) if diff_of else ""
        found.append({"id": f"{repo}#{_pr_of(origin['subject'])}", "repo": repo, "pr": _pr_of(origin["subject"]),
                      "merged_sha": origin["sha"], "base": base, "merged_at": origin["at"].strftime("%Y-%m-%d"),
                      "title": origin["subject"], "how": how, "undone_by": undo_pr, "undone_sha": undo["sha"],
                      "undone_at": undo["at"].strftime("%Y-%m-%d"), "undone_title": undo["subject"],
                      # The whole diff: a person confirms the defect was visible in it, so nothing is cut.
                      "diff": diff, "status": "pending"})
    return found, unmapped


def pending(found: list[dict], outcome_data) -> list[dict]:
    """The candidates not yet in the replay set's file (data/outcome-cases.json
    contents): a change already there by its repository and pull request, or
    by its merged commit, is not asked again."""
    rows = outcome_data.get("cases") if isinstance(outcome_data, dict) else None
    known = {(r.get("repo"), r.get("pr")) for r in rows or [] if isinstance(r, dict)}
    shas = {r.get("merged_sha") for r in rows or [] if isinstance(r, dict)}
    return [c for c in found if (c["repo"], c["pr"]) not in known and c["merged_sha"] not in shas]


def admit(candidate: dict, confirmation: dict, org: str) -> dict:
    """The row a person adds to data/outcome-cases.json for `candidate`, once
    they confirmed it: {by, at, attribution, visible_before_merge, why}.
    Raises ValueError, saying why, unless a person (not a bot) confirmed both
    that this pull request introduced the defect and that it was visible in
    the change before the merge, and the replay set (replaycases.outcome_cases)
    takes the row as it is."""
    if not org:
        raise ValueError(f"no organisation: {replaycases.OUTCOME_FILE} names none")
    if not isinstance(confirmation, dict):
        raise ValueError("no confirmation was given")
    by = str(confirmation.get("by") or "").strip()
    if not by:
        raise ValueError("the confirmation names nobody")
    if by.lower().endswith("[bot]"):
        raise ValueError(f"{by} is a bot: a person confirms an outcome case")
    if confirmation.get("attribution") is not True:
        raise ValueError("attribution is not confirmed: that this pull request introduced the defect")
    if confirmation.get("visible_before_merge") is not True:
        raise ValueError("pre-merge visibility is not confirmed: that the defect was visible in the change before it merged")
    at = str(confirmation.get("at") or "")
    try:
        datetime.strptime(at, "%Y-%m-%d")
    except ValueError:
        raise ValueError("the confirmation's date is not YYYY-MM-DD") from None
    why = str(confirmation.get("why") or "").strip()
    if not why:
        raise ValueError("the confirmation says nothing of what broke")
    row = {"repo": candidate["repo"], "pr": candidate["pr"], "merged_sha": candidate["merged_sha"], "base": candidate["base"],
           "merged_at": candidate["merged_at"], "reverted_by": candidate["undone_by"], "reverted_at": candidate["undone_at"],
           "how": candidate["how"], "why": why,
           "confirmed": {"by": by, "at": at, "attribution": True, "visible_before_merge": True}}
    if not replaycases.outcome_cases({"org": org, "cases": [row]}, org):
        raise ValueError(f"the replay set does not take it: it takes only whole cases undone within {replaycases.OUTCOME_DAYS} days of their merge")
    return row


def add_case(path: str, row: dict, org: str) -> dict:
    """Add `row` (what `admit` made) to the replay set's file at `path`
    (data/outcome-cases.json) for the organisation `org` (the one the row
    was admitted for), and return the file's new contents.

    The builder's write, scoped to that one file and that one row (CR-1,
    CR-66, CR-74): it never creates the file, never changes another row or
    key, and writes only when the file is the replay set's (a dict with a
    `cases` list) for `org`, the row is a person's confirmed case, the case
    is not already there (by repository and pull request, or by merged
    commit), and the replay set (replaycases.outcome_cases) holds exactly
    one more case with it. Raises ValueError, saying why, and leaves the file
    as it was otherwise. The file is replaced whole in one step, never left
    half written. That a ghost's change to the file is refused is the
    engine's guard (controlpaths CLOSED), not this function's."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise ValueError(f"{path} does not exist: the replay set's file is never created here") from None
    except json.JSONDecodeError as problem:
        raise ValueError(f"{path} is not JSON ({problem.msg} at line {problem.lineno})") from None
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError(f"{path} is not the replay set's file: it has no list of cases")
    named = str(data.get("org") or "")
    if not org or not named or named.lower() != org.lower():
        raise ValueError(f"{path} is for organisation {named or '(none)'}, not {org or '(none)'}")
    if not isinstance(row, dict):
        raise ValueError("no row was given")
    confirmed = row.get("confirmed")
    by = str(confirmed.get("by") or "").strip() if isinstance(confirmed, dict) else ""
    if not by or by.lower().endswith("[bot]") or confirmed.get("attribution") is not True or confirmed.get("visible_before_merge") is not True:
        raise ValueError("the row is not a person's confirmed case: it needs both confirmations, by a person")
    rows = [r for r in data["cases"] if isinstance(r, dict)]
    sha = row.get("merged_sha")
    if any((r.get("repo"), r.get("pr")) == (row.get("repo"), row.get("pr")) or (sha and r.get("merged_sha") == sha) for r in rows):
        raise ValueError(f"{row.get('repo')}#{row.get('pr')} is already in {path}")
    before = len(replaycases.outcome_cases(data, org))
    updated = {**data, "cases": [*data["cases"], row]}
    if len(replaycases.outcome_cases(updated, org)) != before + 1:
        raise ValueError(f"the replay set does not take {row.get('repo')}#{row.get('pr')} in {path} (organisation {org})")
    folder = os.path.dirname(os.path.abspath(path))
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=folder, prefix=".outcome-cases-", suffix=".json", delete=False)
    try:
        with handle:
            handle.write(json.dumps(updated, indent=1, ensure_ascii=False) + "\n")
        # The temporary file is made 0600: the cases file keeps its own mode.
        os.chmod(handle.name, os.stat(path).st_mode & 0o7777)
        os.replace(handle.name, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(handle.name)
        raise
    return updated


def prepare(repo_dir: str, repo: str, outcome_data, now: datetime, days: int = DAYS, *,
            org: str | None = None, ref: str = "HEAD") -> dict:
    """The Experiments job's queue (FILE): {schema, repo, days, candidates
    (pending, with their diffs), unmapped}. The CLI takes its owner from the
    cases file. The schedule can supply its configured owner and branch."""
    cases_org = str(outcome_data.get("org") or "") if isinstance(outcome_data, dict) else ""
    org = cases_org if org is None else org
    found, unmapped = candidates(commits(repo_dir, ref), repo, now, days, diff_of=lambda base, sha: _diff(repo_dir, base, sha), org=org)
    existing = outcome_data if cases_org.lower() == org.lower() else {}
    return {"schema": 1, "repo": repo, "days": days, "candidates": pending(found, existing), "unmapped": unmapped}


def _message(message: str) -> tuple[str, str]:
    """(subject, body) of a commit message as git's %s and %b give them."""
    subject, _, rest = (message or "").partition("\n")
    return subject.strip(), rest.lstrip("\n").rstrip("\n")


def api_commits(gh, org: str, repo: str, branch: str, since: datetime) -> list[dict]:
    """The first-parent history of `branch` in GitHub's repository org/repo
    back to `since`, newest first, in `commits`' shape. GitHub lists every
    commit reachable from the branch by date (GET /repos/{owner}/{repo}/commits,
    REST API version 2022-11-28); the first-parent line is walked from the
    branch's head (GET /repos/{owner}/{repo}/branches/{branch}). GitHub's
    refusal (an unknown repository or branch: 404) is raised, never read as an
    empty history."""
    head = ((gh.get(f"repos/{org}/{repo}/branches/{branch}") or {}).get("commit") or {}).get("sha") or ""
    if not _SHA.fullmatch(head):
        raise ValueError(f"GitHub names no head commit for {org}/{repo}@{branch}")
    listed = gh.paginate(f"repos/{org}/{repo}/commits",
                         {"sha": branch, "since": since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, max_pages=MAX_PAGES)
    by_sha = {}
    for item in listed:
        if not isinstance(item, dict) or not _SHA.fullmatch(str(item.get("sha") or "")):
            continue
        commit = item.get("commit") or {}
        subject, body = _message(str(commit.get("message") or ""))
        at = str((commit.get("committer") or {}).get("date") or "").replace("Z", "+00:00")
        if not at:
            # GitHub's description lets commit.committer be null and its date be missing: never guessed.
            raise ValueError(f"GitHub gave commit {item['sha'][:12]} of {org}/{repo} no committer date")
        by_sha[item["sha"]] = {"sha": item["sha"], "parents": [str(p.get("sha") or "") for p in item.get("parents") or [] if isinstance(p, dict)],
                               "at": datetime.fromisoformat(at).astimezone(timezone.utc), "subject": subject, "body": body}
    out, sha, seen = [], head, set()
    while sha in by_sha and sha not in seen:
        seen.add(sha)
        out.append(by_sha[sha])
        sha = by_sha[sha]["parents"][0] if by_sha[sha]["parents"] else ""
    return out


def _merged_as(gh, org: str, repo: str, number: int, sha: str, branch: str) -> str:
    """Why GitHub's pull request #number of org/repo is not the change merged
    as `sha` into `branch`, or '' when it is (GET /repos/{owner}/{repo}/pulls/{n}:
    merged_at, merge_commit_sha, base.ref)."""
    from .github import GitHubError

    try:
        pull = gh.get(f"repos/{org}/{repo}/pulls/{number}") or {}
    except GitHubError as error:
        if error.status == 404:
            return f"GitHub has no pull request #{number} in {repo}"
        return f"GitHub did not answer for #{number} in {repo} ({error.status})"
    if not pull.get("merged_at"):
        return f"#{number} in {repo} was never merged"
    into = str((pull.get("base") or {}).get("ref") or "")
    if into != branch:
        return f"#{number} in {repo} merged into {into or 'an unnamed branch'}, not {branch}"
    if pull.get("merge_commit_sha") != sha:
        return f"#{number} in {repo} merged as {str(pull.get('merge_commit_sha') or 'no commit')[:12]}, not {sha[:12]}"
    return ""


def unverified(gh, org: str, candidate: dict, branch: str) -> str:
    """Why `candidate` is not the change GitHub says it is, or '': the pull
    request that introduced it merged into `branch` as its merged commit, and
    the one that undid it merged there as the undoing commit."""
    return (_merged_as(gh, org, candidate["repo"], candidate["pr"], candidate["merged_sha"], branch)
            or _merged_as(gh, org, candidate["repo"], candidate["undone_by"], candidate["undone_sha"], branch))


def discover(gh, org: str, repos: list[dict], outcome_data, now: datetime, days: int = DAYS) -> dict:
    """The queue across `repos` (GitHub's repository objects: the company's
    in-scope ones), read through GitHub: {schema, repos, days, candidates
    (pending, verified, with their diffs), unmapped, unread}. A repository
    whose history GitHub would not give is in `unread` with why, never an
    empty queue; a candidate GitHub does not confirm (`unverified`), or
    whose diff it gives only in part, is unmapped with why."""
    from .github import GitHubError

    now = now.astimezone(timezone.utc)
    # The introducing change may be up to the replay set's window older than its undoing.
    since = now - timedelta(days=days + replaycases.OUTCOME_DAYS)
    cases_org = str(outcome_data.get("org") or "") if isinstance(outcome_data, dict) else ""
    existing = outcome_data if cases_org.lower() == org.lower() else {}
    found, unmapped, unread, names = [], [], [], []
    for repo in repos:
        name, branch = str(repo.get("name") or ""), str(repo.get("default_branch") or "")
        if not name:
            continue
        names.append(name)
        if not branch:
            unread.append({"repo": name, "error": "GitHub names no default branch"})
            continue
        try:
            history = api_commits(gh, org, name, branch, since)
        except (GitHubError, ValueError) as error:
            unread.append({"repo": name, "error": str(error)})
            continue
        listed, apart = candidates(history, name, now, days, org=org)
        unmapped += [{**row, "repo": name} for row in apart]
        for candidate in pending(listed, existing):
            why = unverified(gh, org, candidate, branch)
            if not why:
                try:
                    diff, cut = gh.text(f"repos/{org}/{name}/compare/{candidate['base']}...{candidate['merged_sha']}",
                                        "application/vnd.github.diff", MAX_DIFF_BYTES)
                except GitHubError as error:
                    diff, cut, why = "", False, f"GitHub did not give its diff ({error.status})"
                if cut:
                    why = f"its diff is larger than {MAX_DIFF_BYTES} bytes, so it cannot be read whole"
            if why:
                unmapped.append({"repo": name, "sha": candidate["undone_sha"], "subject": candidate["undone_title"], "how": candidate["how"], "why": why})
                continue
            found.append({**candidate, "diff": diff})
    return {"schema": 1, "repos": names, "days": days, "candidates": found, "unmapped": unmapped, "unread": unread}


def section(prepared) -> str:
    """The digest's section for the queue, or '' when nothing waits. A
    prepared file with `error` (the job could not read its history) says so."""
    if not isinstance(prepared, dict):
        return ""
    if prepared.get("error"):
        # The job could not read its history: said, never shown as an empty queue.
        return f"## {SECTION}\n\nThe queue could not be read: {prepared['error']}."
    waiting = [c for c in prepared.get("candidates") or [] if isinstance(c, dict) and c.get("id")]
    unmapped = [u for u in prepared.get("unmapped") or [] if isinstance(u, dict)]
    unread = [u for u in prepared.get("unread") or [] if isinstance(u, dict)]
    if not waiting and not unmapped and not unread:
        return ""
    repos = prepared.get("repos") if isinstance(prepared.get("repos"), list) else []
    across = f" across {len(repos)} repositories" if len(repos) > 1 else ""
    lines = [f"## {SECTION}", "",
             f"{len(waiting)} merged change(s) a later revert or fix-forward undid in the last {prepared.get('days', DAYS)} days{across}. None is "
             "replayed until a person confirms it introduced the defect and that the defect was visible before the merge, and adds it to "
             "data/outcome-cases.json (`python3 scripts/outcome_queue.py admit`).", ""]
    lines += [f"- {c['id']} ({c.get('merged_at')}): {c.get('title')}; {c.get('how')} by #{c.get('undone_by')} ({c.get('undone_at')})"
              for c in waiting]
    if unmapped:
        lines += ["", "Not mapped to the change they undo:"]
        lines += [f"- {u['repo'] + ' ' if u.get('repo') else ''}{str(u.get('sha', ''))[:12]} {u.get('subject')}: {u.get('why')}" for u in unmapped]
    if unread:
        # A repository whose history could not be read: said, never counted as one with nothing undone.
        lines += ["", "Not read, so not looked at:"]
        lines += [f"- {u.get('repo')}: {u.get('error')}" for u in unread]
    return "\n".join(lines)
