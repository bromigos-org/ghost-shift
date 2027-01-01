"""The media manifests of the repositories, read from GitHub (docs/media-keeper.md).

A repository that keeps its pictures, clips and diagrams in step with what they
show has `media.toml` (each asset: its outputs, the job that makes it, the
source globs whose change makes it stale) and `media.lock.json` (for each
asset, a digest of its sources and its outputs when it was last made). The
repository's own `tools/media/media.py` makes them; this module only reads
them, at the default branch's tip, through the GitHub API, and says which
assets are fresh, stale, missing, unverified or unlocked.

The digest is the same as `media.py`'s, so both agree on the same commit:
every file of the tree matching any source glob, as "<path> <blob sha1>\\n"
sorted by path, hashed with SHA-256. A glob is a path with `*` (inside one
folder), `**` (any depth) and `?`; a glob ending in "/" means everything
under it. `glob_re` and `sources_digest` below are copied from `media.py`
(tests/test_media.py holds them to it on a fixture).

Nothing here runs a model or writes anywhere. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import tomllib
import urllib.parse

from . import homes
from .forgechecks import FOLDERS
from .forgeread import ForgeError

__all__ = ["glob_re", "sources_digest", "assess", "fetch_repo", "reshoot_state", "snapshot", "MANIFEST", "LOCK", "RESHOOT_WORKFLOW", "RESHOOT_BRANCH"]

MANIFEST = "media.toml"
LOCK = "media.lock.json"
MADE_BY_HAND = ("hand", "generated")
# An asset a ghost may remake by itself: it has a job and is not made by
# hand (media.py's `self_start`), and the job runs in a ghost's shell (the
# job says `shell = true`). A store listing's picture may be remade too; a
# person uploads it to the store afterwards.
# A repository's own re-shoot workflow (docs/media-keeper.md, "Re-shoots in
# CI"): when its default branch has this file, the media doctor dispatches it
# with the due assets instead of filing a ghost's ticket. It makes the
# pictures in that repository's CI (where its build can fetch what it needs),
# commits them with media.lock.json on RESHOOT_BRANCH and pushes it; the
# doctor then opens the pull request with the App, so the repository's checks
# and the reviewers run on it like on any change.
RESHOOT_WORKFLOW = ".github/workflows/media-reshoot.yml"
RESHOOT_BRANCH = "media/reshoot"
MAX_BLOB_BYTES = 2 * 1024 * 1024
MAX_ASSETS = 400
MAX_LISTED = 40  # per repository, assets listed one by one when they are not fresh


def glob_re(pattern: str) -> re.Pattern:
    """`media.py`'s glob, exactly."""
    if pattern.endswith("/"):
        pattern += "**"
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif c == "*":
            out += "[^/]*"
            i += 1
        elif c == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(c)
            i += 1
    return re.compile(out + r"\Z")


def _matching(blobs: dict, patterns) -> dict:
    regs = [glob_re(p) for p in patterns]
    return {p: s for p, s in blobs.items() if any(r.match(p) for r in regs)}


def sources_digest(blobs: dict, patterns) -> tuple[str, int]:
    """(the digest, how many files) of the files of `blobs` ({path: blob sha})
    that match `patterns`: `media.py`'s `sources_digest`, exactly."""
    files = _matching(blobs, patterns)
    h = hashlib.sha256()
    for p in sorted(files):
        h.update(f"{p} {files[p]}\n".encode())
    return h.hexdigest(), len(files)


def _assets(manifest: dict) -> list[dict]:
    """The manifest's assets with its top-level defaults filled in, as `media.py` does."""
    defaults = {k: v for k, v in manifest.items() if not isinstance(v, (dict, list))}
    defaults.update(manifest.get("defaults") or {})
    out = []
    for raw in (manifest.get("assets") or [])[:MAX_ASSETS]:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            continue
        a = {**{k: v for k, v in defaults.items() if k not in ("format", "repo")}, **raw}
        if isinstance(a.get("out"), str):
            a["out"] = [a["out"]]
        a["out"] = [o for o in a.get("out") or [] if isinstance(o, str)]
        a["sources"] = [s for s in a.get("sources") or [] if isinstance(s, str)]
        out.append(a)
    return out


def assess(manifest_text: str, lock_text: str | None, blobs: dict, org: str = "", repo: str = "", head: str = "") -> dict:
    """Every asset's state at one commit, from the two files' text and the
    commit's tree ({path: blob sha}). Never raises on odd input: a manifest
    that does not parse is `{"error": ...}`."""
    try:
        manifest = tomllib.loads(manifest_text)
    except (tomllib.TOMLDecodeError, TypeError, ValueError) as error:
        return {"error": f"{MANIFEST} does not parse: {str(error)[:160]}"}
    try:
        lock = json.loads(lock_text) if lock_text else {}
    except ValueError:
        lock = {}
    if not isinstance(lock, dict):
        lock = {}
    jobs = manifest.get("jobs") if isinstance(manifest.get("jobs"), dict) else {}
    rows = []
    for a in _assets(manifest):
        job = a.get("job") if isinstance(a.get("job"), str) else ""
        how = a.get("how") if isinstance(a.get("how"), str) else ""
        shell = bool((jobs.get(job) or {}).get("shell")) if job else False
        row = {
            "id": a["id"], "how": how, "job": job, "out": a["out"][:6], "public": bool(a.get("public")), "store": bool(a.get("store")),
            "shows": str(a.get("shows") or "")[:200],
            "self_start": bool(job) and how not in MADE_BY_HAND,
            "shell": shell,
        }
        if a.get("upstream"):
            row["upstream"] = str(a["upstream"])[:200]
        if a.get("note"):
            row["note"] = str(a["note"])[:200]
        entry = lock.get(a["id"]) if isinstance(lock.get(a["id"]), dict) else None
        outs = {o: blobs.get(o) for o in a["out"]}
        if not a["out"] or any(v is None for v in outs.values()):
            row["state"] = "missing"
            row["why"] = "not in the repository: " + ", ".join(o for o, v in outs.items() if v is None)[:300]
        elif entry is None:
            row["state"] = "unlocked"
            row["why"] = "never made by media run nor locked"
        else:
            digest, _n = sources_digest(blobs, a["sources"])
            if entry.get("outs") != outs:
                row["state"] = "unverified"
                row["why"] = "an output changed outside media run"
            elif entry.get("sources") == digest:
                row["state"] = "fresh"
            else:
                row["state"] = "stale"
                row["why"] = "a source changed after it was made"
            made_at = entry.get("commit") if isinstance(entry.get("commit"), str) and re.fullmatch(r"[0-9a-f]{7,40}", entry.get("commit") or "") else ""
            row["made"] = str(entry.get("made") or "")[:40]
            if made_at:
                row["made_at_commit"] = made_at
                if org and repo and head and row["state"] in ("stale", "unverified"):
                    row["changes"] = f"https://github.com/{org}/{repo}/compare/{made_at[:12]}...{head[:12]}"
        rows.append(row)
    counts: dict = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return {"assets": rows, "counts": counts}


def _text(gh, org: str, repo: str, path: str, ref: str) -> str:
    data = gh.file_bytes(org, repo, path, ref, MAX_BLOB_BYTES)
    if data is None:
        raise ValueError("not a readable file")
    return data.decode("utf-8", "replace")


def fetch_repo(gh, org: str, repo: dict) -> dict:
    """One repository's media, read at its default branch's tip. The calls:
    one to see whether it has a manifest; for one that does, the tip, the
    tree and its two files. By names every client has: the repository may
    live on the lab forge (agentlib/homes.py)."""
    name, branch = repo["name"], repo.get("default_branch") or "main"
    try:
        if gh.file_text(org, name, MANIFEST, branch)[1] is None:
            if homes.on_forge(gh, name) and not gh.branch_sha(org, name, branch):        # nothing there at all is no answer about the file
                raise ForgeError(404, f"{name} {branch}", "Branch not found")
            return {"repository": name, "manifest": False}
    except Exception as error:  # noqa: BLE001 - GitHubError, or a network error
        return {"repository": name, "manifest": None, "error": f"could not look for {MANIFEST}: {getattr(error, 'status', type(error).__name__)}"}
    try:
        head = gh.branch_sha(org, name, branch)
        tree = gh.get(f"repos/{org}/{name}/git/trees/{urllib.parse.quote(head or branch)}", recursive="1")
        if tree.get("truncated"):
            return {"repository": name, "manifest": True, "head": head, "error": "the tree is too large for one read, so no digest could be made"}
        blobs = {e["path"]: e["sha"] for e in tree.get("tree") or [] if e.get("type") == "blob" and isinstance(e.get("path"), str)}
        manifest_text = _text(gh, org, name, MANIFEST, head or branch)
        lock_text = _text(gh, org, name, LOCK, head or branch) if LOCK in blobs else None
    except Exception as error:  # noqa: BLE001
        return {"repository": name, "manifest": True, "error": f"could not read the manifest or the tree: {getattr(error, 'status', type(error).__name__)}"}
    result = assess(manifest_text, lock_text, blobs, org, name, head or "")
    result.update({"repository": name, "manifest": True, "head": head, "default_branch": branch,
                   "manifest_url": f"https://github.com/{org}/{name}/blob/{(head or branch)[:12]}/{MANIFEST}"})
    if lock_text is None:
        result["note"] = f"no {LOCK}: every asset is unlocked"
    workflow = RESHOOT_WORKFLOW
    if homes.on_forge(gh, name):        # it runs the workflows of the first of its folders there is, and of no other
        workflow = next((f"{folder}/" for folder in FOLDERS if any(path.startswith(f"{folder}/") for path in blobs)), "") + posixpath.basename(workflow)
    if workflow in blobs:
        result["reshoot"] = reshoot_state(gh, org, name, branch, head or "")
    return result


def reshoot_state(gh, org: str, name: str, branch: str, head: str) -> dict:
    """Where a repository's re-shoot stands: {workflow, branch: {sha, ahead,
    date} or None, pr: the open pull request from the branch or None}. The
    calls: the branch, and when there is one, the comparison with the
    default branch and its open pull requests. A read that fails is said
    (`error`) and counts as nothing to do: no dispatch, no pull request."""
    out = {"workflow": RESHOOT_WORKFLOW.rsplit("/", 1)[-1], "branch": None, "pr": None}
    try:
        sha = gh.branch_sha(org, name, RESHOOT_BRANCH)
        if sha:
            compare = gh.get(f"repos/{org}/{name}/compare/{urllib.parse.quote(head or branch)}...{urllib.parse.quote(sha)}")
            commit = ((compare.get("commits") or [{}])[-1] or {}).get("commit") or {}
            out["branch"] = {"sha": sha, "ahead": int(compare.get("ahead_by") or 0), "behind": int(compare.get("behind_by") or 0),
                             "date": str((commit.get("committer") or {}).get("date") or "")[:40],
                             "message": " ".join(str(commit.get("message") or "").split())[:300]}
            pulls = gh.pulls_for_branch(org, name, RESHOOT_BRANCH, state="open")
            if pulls:
                out["pr"] = int(pulls[0].get("number") or 0) or None
    except Exception as error:  # noqa: BLE001 - GitHubError, or a network error
        out["error"] = f"could not read the re-shoot branch: {getattr(error, 'status', type(error).__name__)}"
    return out


def compact(result: dict) -> dict:
    """What a model is shown of one repository: the counts, every asset that
    is not fresh (worst first, at most MAX_LISTED), and the fresh ones by id."""
    if not result.get("assets"):
        return result
    order = {"missing": 0, "stale": 1, "unverified": 2, "unlocked": 3, "fresh": 4}

    def weight(row):
        # Store and public pictures first: what outsiders see.
        return (order.get(row["state"], 5), not row.get("store"), not row.get("public"), row["id"])

    rows = sorted(result["assets"], key=weight)
    due = [r for r in rows if r["state"] != "fresh"]
    out = {k: v for k, v in result.items() if k != "assets"}
    out["not_fresh"] = due[:MAX_LISTED]
    if len(due) > MAX_LISTED:
        out["not_fresh_more"] = [r["id"] for r in due[MAX_LISTED:]]
    out["fresh_ids"] = [r["id"] for r in rows if r["state"] == "fresh"]
    return out


def snapshot(gh, org: str, repos: list[dict], full: bool = False) -> dict:
    """`_media.json`: every repository in scope, with its manifest's states,
    or "no manifest"."""
    out = {"schema": 1, "repositories": []}
    for repo in repos:
        result = fetch_repo(gh, org, repo)
        out["repositories"].append(result if full else compact(result))
    return out
