"""A ticket's workspace, kept every turn and given to the next attempt
(docs/how-it-works.md, "The workspace is kept every turn").

The owner, 12 Dec 2026: workspaces are never thrown away. A run that dies
(its machine lost, its job cancelled, its pod killed) left nothing for the
next attempt: its commits and its uncommitted files went with the machine.
Now, in the model's job (which holds no GitHub credential, only the media
grant the broker bound to the ticket):

  1. `checkpoint` keeps the workspace in the lab's company storage through
     the broker (PUT /v1/media/workspace/<name>, broker.py `workspace`):
     every few minutes from a hook after the model's tool calls
     (scripts/workspace_hook.py), and once more when the job ends, also when
     it is cancelled (work.py `keep-workspace`, `if: always()`). What it
     keeps: the commits since the attempt's start and a WIP commit of every
     file left uncommitted (tracked and untracked, `.gitignore` respected,
     never a secret-shaped path), as a git bundle; at the end also the
     ignored files worth keeping (never build outputs or secrets) as a tar;
     and what they are (`workspace.json`). The working tree, the index and
     the branch are never touched: the WIP commit is made from a scratch
     index and lives only in the bundle.
  2. `restore`, before the model starts a new attempt, reads it back (GET,
     a grant for the same ticket only) when the attempt has not got that
     work already, and merges it in on top of where the attempt starts (a
     merge commit, never a rebase or a force); then the ignored files, where
     no file of that name is. Anything that does not fit (a commit it needs
     that the clone lacks, a conflict) is left, said in the log, and the
     attempt starts as it would have.

The bundle is unreviewed work, held to every check a new commit is (the
verify job reads the whole change since the attempt's start).

On the lab forge too (agentlib/forgework.py), when the run's egress grant
names one: each kept WIP commit is also pushed to the run's own forge
branch (`forge` in workspace.json), and `restore` brings the ticket's
forge branch in first. Without a forge in the grant, nothing changes.

Standard library only.
"""

from __future__ import annotations

import fnmatch
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

from . import forgework
from .highrisk import SECRET_DIRS, SECRET_GLOBS   # never kept, wherever they are

__all__ = ["NAMES", "CHECKPOINT_SECONDS", "SECRET_GLOBS", "BUILD_DIRS", "MAX_BYTES", "secret_path", "checkpoint", "restore", "due"]

NAMES = ("workspace.bundle", "ignored.tar", "notes.md", "workspace.json")
TYPES = {"bundle": "application/x-git-bundle", "tar": "application/x-tar", "md": "text/markdown; charset=utf-8", "json": "application/json"}
# How often the hook keeps the workspace during a run, at most.
CHECKPOINT_SECONDS = 300
# The broker's MAX_MEDIA_OBJECT_BYTES: a larger file is not sent.
MAX_BYTES = 48 * 1024 * 1024
TIMEOUT_SECONDS = 60
WIP_SUBJECT = "WIP: the workspace as the attempt left it"
MERGE_SUBJECT = "Carry on from the last attempt's workspace"
SHA_RE = re.compile(r"[0-9a-f]{40}")
GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
# Ignored files that are build outputs or caches: never kept, they are made again.
BUILD_DIRS = ("node_modules", ".venv", "venv", "__pycache__", "target", "build", "dist", "out", ".next", ".nuxt", ".gradle", ".dart_tool",
              ".pub-cache", ".cache", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "coverage", ".turbo", ".parcel-cache", "Pods",
              "DerivedData", ".build", "bin", "obj", ".terraform", ".git")
MAX_IGNORED_FILE_BYTES = 4 * 1024 * 1024


def secret_path(path: str) -> bool:
    """Whether a path is shaped like a credential or a key (never kept)."""
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    if any(fnmatch.fnmatch(name, glob) or fnmatch.fnmatch(name.lower(), glob) for glob in SECRET_GLOBS):
        return True
    joined = "/".join(parts[:-1])
    return any(f"/{d}/" in f"/{joined}/" for d in SECRET_DIRS)


def due(stamp: str, now: float, every: float = CHECKPOINT_SECONDS) -> bool:
    """Whether the hook keeps the workspace now (and marks it), at most once every `every` seconds."""
    try:
        if now - os.path.getmtime(stamp) < every:
            return False
    except OSError:
        pass
    try:
        with open(stamp, "w", encoding="ascii") as handle:
            handle.write(str(int(now)))
        os.utime(stamp, (now, now))      # the caller's clock, not the disk's: the two may differ (tests/clock_ahead)
    except OSError:
        return False
    return True


def _git(checkout: str, *args: str, index: str = "", check: bool = False, data: bytes | None = None) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "LANG": "C.UTF-8", "HOME": os.environ.get("HOME", "/tmp")}
    if index:
        env["GIT_INDEX_FILE"] = index
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "credential.helper=", *args],
                          cwd=checkout, env=env, capture_output=True, input=data, check=check)


def _out(done: subprocess.CompletedProcess) -> str:
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""


def _grant(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as handle:
            found = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(found, dict) or not GRANT_RE.fullmatch(str(found.get("grant") or "")) or not URL_RE.fullmatch(str(found.get("url") or "")):
        return None
    return found


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _call(grant: dict, method: str, name: str, body: bytes | None = None) -> tuple[int, bytes]:
    """One call to the broker's workspace route: (status, body); (0, b'') when it could not be reached."""
    kind = TYPES[name.rsplit(".", 1)[-1]]
    headers = {"Authorization": f"Bearer {grant['grant']}", "User-Agent": "agent-workspace"}
    if method == "PUT":
        headers["Content-Type"] = kind
    request = urllib.request.Request(f"{grant['url']}/v1/media/workspace/{name}", data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as answer:
            return answer.status, answer.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, b""
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b""


def _wip(checkout: str, scratch: str) -> str:
    """A commit of every file as it is now on top of HEAD (secret-shaped
    paths left out), made from a scratch index: the working tree, the index
    and the branch are untouched. HEAD itself when nothing is uncommitted;
    '' when there is no HEAD."""
    head = _out(_git(checkout, "rev-parse", "--verify", "-q", "HEAD^{commit}"))
    if not SHA_RE.fullmatch(head):
        return ""
    index = os.path.join(scratch, "index")
    if _git(checkout, "read-tree", "HEAD", index=index).returncode != 0 or _git(checkout, "add", "-A", index=index).returncode != 0:
        return head
    listed = _git(checkout, "diff", "--cached", "--name-only", "-z", "--no-renames", "HEAD", index=index).stdout.decode("utf-8", "replace")
    secrets = [path for path in listed.split("\0") if path and secret_path(path)]
    if secrets:
        # As HEAD has them: a new one is left out, a changed one keeps its committed text.
        _git(checkout, "reset", "-q", "HEAD", "--", *secrets, index=index)
    tree = _out(_git(checkout, "write-tree", index=index))
    if not tree or tree == _out(_git(checkout, "rev-parse", "HEAD^{tree}")):
        return head
    return _out(_git(checkout, "commit-tree", tree, "-p", head, "-m", WIP_SUBJECT))


def _ignored_tar(checkout: str) -> bytes:
    """The ignored files worth keeping, as a tar: never under a build or
    cache directory, never secret-shaped, never a link, each at most
    MAX_IGNORED_FILE_BYTES, in all at most MAX_BYTES. b'' when there are none."""
    listed = _git(checkout, "ls-files", "-z", "--others", "--ignored", "--exclude-standard").stdout.decode("utf-8", "replace")
    buffer, total = io.BytesIO(), 0
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path in sorted(p for p in listed.split("\0") if p):
            parts = path.split("/")
            if any(part in BUILD_DIRS for part in parts[:-1]) or secret_path(path):
                continue
            full = os.path.join(checkout, path)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            size = os.path.getsize(full)
            if size > MAX_IGNORED_FILE_BYTES or total + size > MAX_BYTES - 1024 * 1024:
                continue
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.mtime = size, 0o644, int(os.path.getmtime(full))
            with open(full, "rb") as handle:
                tar.addfile(info, handle)
            total += size
    return buffer.getvalue() if total else b""


def checkpoint(checkout: str, base: str, grant_file: str, run: str, attempt: str, final: bool = False, notes: str = "") -> dict:
    """Keep the workspace now: the work since `base` with a WIP commit of
    what is uncommitted, as a bundle; at the end (`final`) also the ignored
    files and `notes`. Returns {"kept": [names], "head": sha, "why": why not}."""
    out = {"kept": [], "head": "", "why": ""}
    grant = _grant(grant_file)
    if grant is None:
        out["why"] = "no media grant"
        return out
    if not SHA_RE.fullmatch(base or "") or not os.path.isdir(os.path.join(checkout, ".git")):
        out["why"] = "no clone or no start"
        return out
    with tempfile.TemporaryDirectory(prefix="workspace-") as scratch:
        tip = _wip(checkout, scratch)
        if not tip:
            out["why"] = "no commit to keep"
            return out
        parent = _out(_git(checkout, "rev-parse", "HEAD"))
        ref = "refs/workspace/keep"
        if _git(checkout, "update-ref", "--no-deref", ref, tip).returncode != 0:
            out["why"] = "the workspace could not be marked"
            return out
        try:
            bundle = os.path.join(scratch, "workspace.bundle")
            counted = _out(_git(checkout, "rev-list", "--count", f"{base}..{ref}"))
            if counted in ("", "0"):
                out["why"] = "nothing new since the attempt started"
                return out
            made = _git(checkout, "bundle", "create", "-q", bundle, f"{base}..{ref}")
            if made.returncode != 0:
                # Said with git's own words (2026-12-16: a test saw this only as "could not be bundled within the
                # limit", which told a failed git apart from a big workspace by nothing).
                said = next((line.strip() for line in made.stderr.decode("utf-8", "replace").splitlines() if line.strip()), "")
                out["why"] = f"git could not bundle the workspace (exit {made.returncode}" + (f": {said[:200]}" if said else "") + ")"
                return out
            if os.path.getsize(bundle) > MAX_BYTES:
                out["why"] = f"the workspace is larger than the {MAX_BYTES // (1024 * 1024)} MB a keep may be"
                return out
            with open(bundle, "rb") as handle:
                data = handle.read()
            forge = forgework.read(_temp_of(grant_file))
            refused = forgework.push(checkout, forge, tip, forge["wip"], force=True) if forge is not None else ""
            pushed = forge is not None and not refused
            if refused:
                # Said, not swallowed: the record then names no forge branch, and the next attempt brings in the kept
                # bundle instead (test_forge_work's one KeyError on 2026-12-15 had no word of why).
                out["forge_why"] = refused
                print(f"::warning::the WIP commit did not reach the lab forge: {refused}")
        finally:
            _git(checkout, "update-ref", "-d", ref)
    files = [("workspace.bundle", data)]
    if final:
        ignored = _ignored_tar(checkout)
        if ignored:
            files.append(("ignored.tar", ignored))
        if notes.strip():
            files.append(("notes.md", notes.encode("utf-8")[:MAX_BYTES]))
    record = {"schema": 1, "run": str(run), "attempt": str(attempt), "base": base, "parent": parent, "head": tip,
              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "final": bool(final), "files": [name for name, _ in files]}
    if pushed:
        record["forge"] = {"branch": forge["wip"], "head": tip}
    files.append(("workspace.json", json.dumps(record, sort_keys=True).encode("ascii")))
    for name, body in files:
        status, _answer = _call(grant, "PUT", name, body)
        if status != 200:
            out["why"] = f"the broker kept {', '.join(out['kept']) or 'nothing'} (answered {status or 'nothing'} for {name})"
            return out
        out["kept"].append(name)
    out["head"] = tip
    return out


def _temp_of(grant_file: str) -> str:
    """The job's temp directory: the media grant is at <temp>/agent-media/grant.json."""
    return os.path.dirname(os.path.dirname(os.path.abspath(grant_file)))


def _bring_in(checkout: str, head: str, made: list | None = None, source: str = "") -> str:
    """Merge `head` on top of HEAD (a fast-forward when it builds on it, a
    merge commit otherwise, never a rebase or a force): '' or why not. A
    merge commit it makes goes into `made` ({commit, parents, from}): this
    job's own record, kept in its memory before any writer starts, for the
    verify job's account of a branch it refuses (2026-12-25, control#5368)."""
    if _git(checkout, "merge-base", "--is-ancestor", "HEAD", head).returncode == 0:
        done = _git(checkout, "merge", "-q", "--ff-only", head)
    else:
        done = _git(checkout, "merge", "-q", "--no-ff", "--no-edit", "-m", MERGE_SUBJECT, head)
        if done.returncode != 0:
            _git(checkout, "merge", "--abort")
        elif made is not None:
            parents = _out(_git(checkout, "rev-list", "--parents", "-n", "1", "HEAD")).split()
            if parents:
                made.append({"commit": parents[0], "parents": parents[1:], "from": source})
    return "" if done.returncode == 0 else "the kept work does not merge cleanly with where this attempt starts"


def _from_forge(checkout: str, forge: dict, made: list | None = None) -> str:
    """The ticket's branch on the lab forge, brought in when this attempt
    has not got it: its head, or '' when there is none to bring."""
    ref = "refs/workspace/forge"
    try:
        head = forgework.fetch(checkout, forge, forge["handoff"], ref)
        if not head or _git(checkout, "merge-base", "--is-ancestor", head, "HEAD").returncode == 0:
            return ""
        return "" if _bring_in(checkout, head, made, "forge") else head
    finally:
        _git(checkout, "update-ref", "-d", ref)


def restore(checkout: str, grant_file: str, default_ref: str) -> dict:
    """Before a new attempt's model starts: bring in the last attempt's kept
    workspace when this attempt has not got its work already: from the lab
    forge first when the run has one (`forge`: the head it brought), then
    the kept bundle. Returns {"restored": bool, "head": sha, "files": n, "merges": [the merge commits it made],
    "why": why not}."""
    forge = forgework.read(_temp_of(grant_file))
    made: list = []
    brought = _from_forge(checkout, forge, made) if forge is not None else ""
    out = _restore_kept(checkout, grant_file, default_ref, made)
    out["merges"] = made
    if brought:
        out["forge"] = brought
        if not out["restored"]:
            out.update(restored=True, head=_out(_git(checkout, "rev-parse", "HEAD")), why="")
    return out


def _restore_kept(checkout: str, grant_file: str, default_ref: str, made: list | None = None) -> dict:
    out = {"restored": False, "head": "", "files": 0, "why": ""}
    grant = _grant(grant_file)
    if grant is None:
        out["why"] = "no media grant"
        return out
    status, raw = _call(grant, "GET", "workspace.json")
    if status != 200:
        out["why"] = "no kept workspace" if status == 404 else f"the broker answered {status or 'nothing'}"
        return out
    try:
        record = json.loads(raw)
    except ValueError:
        record = None
    if not isinstance(record, dict) or not all(SHA_RE.fullmatch(str(record.get(k) or "")) for k in ("base", "parent", "head")):
        out["why"] = "the kept workspace's record is not usable"
        return out
    head, parent = record["head"], record["parent"]
    contains = lambda older, newer: _git(checkout, "merge-base", "--is-ancestor", older, newer).returncode == 0  # noqa: E731
    known = _git(checkout, "cat-file", "-e", f"{head}^{{commit}}").returncode == 0
    if known and contains(head, "HEAD"):
        out["why"] = "this attempt has that work already"
        return out
    if (_git(checkout, "cat-file", "-e", f"{parent}^{{commit}}").returncode == 0 and contains(parent, "HEAD")
            and not contains(parent, default_ref)):
        # This attempt starts from later work of the same ticket (the stopped attempt's pushed commits): it is newer.
        out["why"] = "this attempt starts from newer work"
        return out
    status, raw = _call(grant, "GET", "workspace.bundle")
    if status != 200 or not raw:
        out["why"] = f"the kept bundle could not be read ({status or 'no answer'})"
        return out
    with tempfile.TemporaryDirectory(prefix="workspace-") as scratch:
        bundle = os.path.join(scratch, "workspace.bundle")
        with open(bundle, "wb") as handle:
            handle.write(raw)
        if _git(checkout, "bundle", "verify", "-q", bundle).returncode != 0:
            out["why"] = "the clone lacks the commit the kept work starts from"
            return out
        if _git(checkout, "fetch", "-q", "--no-tags", bundle, "refs/workspace/keep:refs/workspace/restored").returncode != 0:
            out["why"] = "the kept bundle could not be read into the clone"
            return out
    try:
        if _out(_git(checkout, "rev-parse", "refs/workspace/restored")) != head:
            out["why"] = "the kept bundle is not the work its record names"
            return out
        why = _bring_in(checkout, head, made, "kept")
        if why:
            out["why"] = why
            return out
    finally:
        _git(checkout, "update-ref", "-d", "refs/workspace/restored")
    out["restored"], out["head"] = True, _out(_git(checkout, "rev-parse", "HEAD"))
    if "ignored.tar" in (record.get("files") or []):
        status, raw = _call(grant, "GET", "ignored.tar")
        if status == 200 and raw:
            out["files"] = _untar(checkout, raw)
    return out


def _untar(checkout: str, raw: bytes) -> int:
    """The kept ignored files, each only where no file of that name is and
    git ignores it: regular files only, never outside the clone, never a
    secret-shaped path."""
    placed = 0
    root = os.path.realpath(checkout)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            for member in tar.getmembers():
                name = member.name
                if not member.isfile() or name.startswith("/") or ".." in name.split("/") or secret_path(name) or name.startswith(".git/"):
                    continue
                target = os.path.realpath(os.path.join(root, name))
                if not target.startswith(root + os.sep) or os.path.lexists(target):
                    continue
                if _git(checkout, "check-ignore", "-q", "--no-index", "--", name).returncode != 0:
                    continue
                source = tar.extractfile(member)
                if source is None:
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with source, open(target, "xb") as handle:
                    handle.write(source.read(MAX_IGNORED_FILE_BYTES + 1)[:MAX_IGNORED_FILE_BYTES])
                placed += 1
    except (tarfile.TarError, OSError):
        return placed
    return placed
