"""Bringing an approved pull request up to date with its base, and reviewing
again only what the update changed (ticket 2016, part 2 of control#887).

An approved ghost pull request that fell behind its base, or conflicts with
it, used to wait for a person (or a whole new writer run) although its
change was already judged. Here the ghost's update:

  1. `needs_update`  says whether a pull request is due one: open, not a
                     draft, approved for exactly its current head, and GitHub
                     says it conflicts (`mergeable` false, `mergeable_state`
                     `dirty`) or is behind its base (`behind`);
  2. `update`        in a checkout of the pull request's branch, merges the
                     base's tip in; a conflict goes to the ghost's resolver
                     (the writer), never to a mechanical "ours"/"theirs";
                     it runs only in a clean checkout of the pull request's
                     own branch. The result is verified (nothing left
                     unmerged, no conflict marker of the file's own width in
                     what is staged, the new head descending from both the
                     approved head and the base's tip, the caller's own
                     check), the files to review again are worked out, and
                     only then is it pushed, with a lease on the approved
                     head so a branch that moved meanwhile is never
                     overwritten. A rollback that fails is said, so the
                     checkout is not used again;
  3. `rereview_files` lists the files whose proposed change differs after
                     the update: each file's own edits against the merge base
                     (text edits at base-adjusted positions and binary blob
                     pairs), before and after. A file only the base changed
                     is not in it, nor is one whose edits merged in
                     unchanged, even beside a line the base edited. Those
                     files, and only those, are handed to the review request;
                     a request that fails is said (`review_failed`) and
                     `review_update` asks it again for the pushed head.

Nothing here decides when a tick runs it: the planner's start and merge rules
(scripts/agentlib/planner.py, gated) are not changed by this module.

Standard library only.
"""

from __future__ import annotations

import dataclasses
import os
import re
import subprocess

__all__ = ["Update", "needs_update", "update", "review_update", "rereview_files", "MARKERS", "markers"]

# The lines git writes into a file it could not merge (git-merge(1), "HOW CONFLICTS ARE PRESENTED"), at
# git's default width of 7; a file's `conflict-marker-size` attribute (gitattributes(5)) changes the width.
MARKER_SIZE = 7
_SHA = re.compile(r"[0-9a-f]{40}")
_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@[^\n]*\n", re.M)
_OPERATIONS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD",
               "rebase-apply", "rebase-merge", "sequencer", "BISECT_START", "index.lock")


def markers(size: int = MARKER_SIZE) -> re.Pattern:
    """The conflict marker lines of width `size`."""
    n = max(1, int(size))
    return re.compile(rf"^(<{{{n}}}|={{{n}}}|>{{{n}}}|\|{{{n}}})( |$)", re.M)


MARKERS = markers()


@dataclasses.dataclass
class Update:
    """What the update did. `status` is one of:
    `updated`       the branch was pushed with the base merged in (and any review asked);
    `review_failed` the branch was pushed, but asking the review failed: ask it again with
                    `review_update` for `new_head` (the old approval no longer names the head);
    `unresolved`    a conflict the resolver did not settle: nothing pushed;
    `failed`        the checkout was not fit, the merged result did not verify, or the push
                    was refused: nothing pushed.
    `restored` is False when rolling the checkout back failed: it must not be used again."""
    status: str
    old_head: str
    new_head: str = ""
    base: str = ""
    conflicts: list = dataclasses.field(default_factory=list)
    rereview: list = dataclasses.field(default_factory=list)
    reviewed: bool = False
    restored: bool = True
    why: str = ""


def needs_update(pull: dict, approved_sha: str) -> str:
    """'conflict' or 'behind' when this approved pull request is due an
    update; '' when it is not (closed, a draft, not approved for its current
    head, up to date, or GitHub has not worked out whether it merges yet).

    `pull` is GitHub's pull request object (REST "Get a pull request",
    api.github.com/repos/{owner}/{repo}/pulls/{n}, API version 2022-11-28):
    `state`, `draft`, `head.sha`, `mergeable` (true, false, or null while
    GitHub computes it) and `mergeable_state` (`clean`, `behind`, `dirty`,
    `blocked`, `unstable`, `unknown`, `draft`, `has_hooks`)."""
    if not isinstance(pull, dict) or pull.get("state") != "open" or pull.get("draft"):
        return ""
    head_info = pull.get("head")
    head = head_info.get("sha") if isinstance(head_info, dict) else None
    if not _full_sha(head) or head != approved_sha:
        return ""
    if pull.get("mergeable") is False or pull.get("mergeable_state") == "dirty":
        return "conflict"
    if pull.get("mergeable_state") == "behind":
        return "behind"
    return ""


def _full_sha(value) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _git(args: list, cwd: str, check: bool = True) -> subprocess.CompletedProcess:
    # Every path passed to Git is literal. Keep path and patch bytes intact.
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C", GIT_LITERAL_PATHSPECS="1")
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {_detail(out, 500)}")
    return out


def _detail(out: subprocess.CompletedProcess, limit: int = 300) -> str:
    return (out.stderr or out.stdout).decode("utf-8", "replace").strip()[:limit]


def _oid(cwd: str, ref: str) -> str:
    return _git(["rev-parse", "--verify", ref], cwd).stdout.strip().decode("ascii")


def _ancestor(cwd: str, older: str, newer: str) -> bool:
    result = _git(["merge-base", "--is-ancestor", older, newer], cwd, check=False)
    if result.returncode not in (0, 1):
        raise RuntimeError(f"git merge-base failed: {_detail(result)}")
    return result.returncode == 0


def _paths(out: bytes) -> set[bytes]:
    return set(out.split(b"\0")) - {b""}


def _changed(cwd: str, a: str, b: str) -> set[bytes]:
    return _paths(_git(["diff", "--no-renames", "--name-only", "-z", a, b], cwd).stdout)


def _patch(cwd: str, a: str, b: str, path: bytes) -> bytes:
    return _git(["diff", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv",
                 "--binary", "--full-index", "--diff-algorithm=myers", "--no-indent-heuristic",
                 "-U0", a, b, "--", path], cwd).stdout


def _edits(patch: bytes) -> tuple[bytes, list[tuple[int, int, bytes]]]:
    hunks = list(_HUNK.finditer(patch))
    header = patch[:hunks[0].start()] if hunks else patch
    if b"\nGIT binary patch\n" not in header:
        header = re.sub(rb"^index [^\n]+\n", b"", header, flags=re.M)
    edits = []
    for index, hunk in enumerate(hunks):
        length = int(hunk[2]) if hunk[2] is not None else 1
        # Git reports the preceding line for an empty span and the first
        # affected line otherwise. Convert both to zero-based boundaries.
        start = int(hunk[1]) - bool(length)
        end = hunks[index + 1].start() if index + 1 < len(hunks) else len(patch)
        edits.append((start, length, patch[hunk.end():end]))
    return header, edits


def _same_edits(cwd: str, before: str, old_head: str, after: str, new_head: str, path: bytes) -> bool:
    old_header, old_edits = _edits(_patch(cwd, before, old_head, path))
    new_header, new_edits = _edits(_patch(cwd, after, new_head, path))
    if old_header != new_header or len(old_edits) != len(new_edits):
        return False
    if before == after or not old_edits:
        return old_edits == new_edits

    base_patch = _patch(cwd, before, after, path)
    if b"\nGIT binary patch\n" in base_patch:
        return False
    base_hunks = iter(_HUNK.finditer(base_patch))
    base = next(base_hunks, None)
    shift = 0
    for (start, length, body), new_edit in zip(old_edits, new_edits):
        while base is not None:
            removed = int(base[2]) if base[2] is not None else 1
            base_start = int(base[1]) - bool(removed)
            if base_start >= start + length:
                # Two inserts at the same gap cannot be mapped unambiguously.
                if not length and base_start == start:
                    return False
                break
            if base_start + removed > start:
                return False
            added = int(base[3]) if base[3] is not None else 1
            shift += added - removed
            base = next(base_hunks, None)
        if (start + shift, length, body) != new_edit:
            return False
    return True


def rereview_files(cwd: str, old_base: str, old_head: str, new_base: str, new_head: str) -> list:
    """Return paths whose proposed edits differ against the two merge bases."""
    before = _git(["merge-base", old_base, old_head], cwd).stdout.strip().decode("ascii")
    after = _git(["merge-base", new_base, new_head], cwd).stdout.strip().decode("ascii")
    paths = _changed(cwd, before, old_head) | _changed(cwd, after, new_head)
    return [os.fsdecode(path) for path in sorted(paths)
            if not _same_edits(cwd, before, old_head, after, new_head, path)]


def review_update(cwd: str, base: str, approved_sha: str, new_head: str, review) -> list:
    """Ask the review for an update already pushed (after `review_failed`):
    the files whose proposed change differs, worked out again from the
    commits, handed to `review(files, approved_sha, new_head)`; returns them.
    Refuses a `new_head` that does not descend from both commits. A failing
    `review` raises, so the caller can try again."""
    if not (_ancestor(cwd, approved_sha, new_head) and _ancestor(cwd, base, new_head)):
        raise ValueError("the updated head does not descend from both the approved head and the base")
    files = rereview_files(cwd, base, approved_sha, base, new_head)
    if files:
        review(list(files), approved_sha, new_head)
    return files


def _unmerged(cwd: str) -> list[str]:
    out = _git(["diff", "--name-only", "--diff-filter=U", "-z"], cwd).stdout
    return [os.fsdecode(path) for path in sorted(_paths(out))]


def _marker_sizes(cwd: str, path: str) -> set[int]:
    out = _git(["check-attr", "-z", "conflict-marker-size", "--", path], cwd).stdout.split(b"\0")
    value = out[2]
    sizes = {int(value) if value.isdigit() and int(value) > 0 else MARKER_SIZE}
    conflicted = os.path.join(cwd, path)
    if os.path.isfile(conflicted) and not os.path.islink(conflicted):
        with open(conflicted, "rb") as handle:
            # Merge reads attributes before checking out the merged tree.
            # An incoming .gitattributes change can give check-attr a different width.
            starts, ends = set(), set()
            for line in handle:
                start = re.match(rb"^(<+) ", line)
                end = re.match(rb"^(>+) ", line)
                if start:
                    starts.add(len(start[1]))
                if end:
                    ends.add(len(end[1]))
        sizes.update(starts & ends)
    return sizes


def _branch(cwd: str) -> bytes:
    return _git(["symbolic-ref", "-q", "HEAD"], cwd, check=False).stdout.rstrip(b"\n")


def _operation(cwd: str, *, allow_merge: bool = False) -> str:
    names = _OPERATIONS[1:] if allow_merge else _OPERATIONS
    paths = _git(["rev-parse", *(arg for name in names for arg in ("--git-path", name))], cwd).stdout
    return next((name for name, path in zip(names, paths.split(b"\n"))
                 if os.path.lexists(os.path.join(cwd, os.fsdecode(path)))), "")


def _status(cwd: str, *, untracked_only: bool = False) -> bytes:
    records = _git(["status", "--porcelain=v1", "-z", "--no-renames", "--ignore-submodules=none",
                    "--untracked-files=all", "--ignored=matching"], cwd).stdout.split(b"\0")
    if untracked_only:
        records = [entry for entry in records if entry.startswith((b"?? ", b"!! "))]
    return b"".join(records)


def _rollback(cwd: str, branch_ref: bytes, head: str, result: Update, why: str, status: str = "failed") -> Update:
    result.status, result.why = status, why
    try:
        if _branch(cwd) != branch_ref:
            raise RuntimeError("the checkout changed branches")
        operation = _operation(cwd, allow_merge=True)
        if operation:
            raise RuntimeError(f"Git state {operation} is present")
        if _status(cwd, untracked_only=True):
            raise RuntimeError("untracked or ignored files remain")
        _git(["reset", "-q", "--hard", head], cwd)
        if _branch(cwd) != branch_ref or _oid(cwd, "HEAD") != head or _status(cwd) or _operation(cwd):
            raise RuntimeError("the checkout did not return to its original clean state")
    except (RuntimeError, OSError) as error:
        result.restored = False
        result.why += f"; the checkout was not restored ({error}) and must not be used again"
    return result


def _staged_entries(cwd: str, paths: list[str]) -> dict[str, tuple[bytes, bytes]]:
    entries = {}
    for entry in _git(["ls-files", "--stage", "-z", "--", *paths], cwd).stdout.split(b"\0"):
        if entry:
            meta, name = entry.split(b"\t", 1)
            mode, oid, _stage = meta.split()
            entries[os.fsdecode(name)] = (mode, oid)
    return entries


def _stage_resolution(cwd: str, paths: list[str], sizes: dict[str, set[int]]) -> str:
    indexed = _staged_entries(cwd, paths)
    # An already staged deletion has neither a worktree file nor an index entry.
    remaining = [path for path in paths if path in indexed or os.path.lexists(os.path.join(cwd, path))]
    if remaining:
        _git(["add", "-A", "--", *remaining], cwd)
    left = _unmerged(cwd)
    if left:
        return f"still unmerged: {', '.join(left[:5])}"
    for path, (mode, oid) in _staged_entries(cwd, paths).items():
        if mode == b"160000":
            continue  # A gitlink points to a commit in the submodule.
        staged = _git(["cat-file", "blob", oid], cwd).stdout
        for size in sizes.get(path, {MARKER_SIZE}):
            pattern = markers(size).pattern.replace("( |$)", r"( |\r?$)")
            if re.search(pattern.encode("ascii"), staged, re.M):
                return f"conflict markers are still in `{path}`"
    return ""


def update(cwd: str, branch: str, base: str, approved_sha: str, resolve, review, check=None,
           remote: str = "origin", message: str = "") -> Update:
    """Merge `remote`/`base` into `branch` (checked out in `cwd`, clean, at the
    approved head), verify it, work out the files to review again, and push
    it; then call `review(files, old_head, new_head)` with those files, when
    there are any.

    `resolve(cwd, paths)` is the ghost's resolver: it edits the conflicted
    files in the work tree, leaving the merge in progress, and returns True
    when it settled them (it need not stage them). `check(cwd)`, when given,
    is the caller's own verification of the merged tree (its tests) and
    returns True to go on. Nothing is pushed, and no review is asked, unless
    every step holds."""
    result = Update(status="failed", old_head=approved_sha)
    if not _full_sha(approved_sha):
        result.why = "the approved head must be a full commit SHA"
        return result
    branch_ref = os.fsencode(f"refs/heads/{branch}")
    try:
        if _branch(cwd) != branch_ref:
            result.why = f"the checkout is not on `{branch}`"
            return result
        operation = _operation(cwd)
        if operation:
            result.why = f"the checkout has an in-progress Git operation or lock ({operation})"
            return result
        if _status(cwd):
            result.why = "the checkout is not clean (uncommitted, untracked or ignored files)"
            return result
        _git(["fetch", "--quiet", "--", remote, f"+refs/heads/{base}:refs/remotes/{remote}/{base}",
              f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"], cwd)
        head = _oid(cwd, "HEAD")
        remote_head = _oid(cwd, f"refs/remotes/{remote}/{branch}")
        tip = result.base = _oid(cwd, f"refs/remotes/{remote}/{base}")
        if head != approved_sha or remote_head != approved_sha:
            result.why = "the branch is not at the approved head, so its approval does not cover it"
            return result
        if _ancestor(cwd, tip, head):
            result.why = "the branch already contains the base's tip"
            return result
    except (RuntimeError, OSError) as error:
        result.why = str(error)
        return result

    def rollback(why: str, status: str = "failed") -> Update:
        return _rollback(cwd, branch_ref, head, result, why, status)

    words = message or f"Merge {base} into {branch} to keep the approved change current"
    try:
        merged = _git(["merge", "--no-ff", "--no-edit", "--no-overwrite-ignore", "-m", words, tip],
                      cwd, check=False)
        if merged.returncode != 0:
            result.conflicts = _unmerged(cwd)
            if not result.conflicts:
                return rollback(f"the merge failed without a conflict: {_detail(merged)}")
            sizes = {path: _marker_sizes(cwd, path) for path in result.conflicts}
            try:
                settled = bool(resolve(cwd, list(result.conflicts)))
            except Exception as error:
                return rollback(f"the resolver failed: {type(error).__name__}: {str(error)[:200]}", "unresolved")
            if not settled:
                return rollback(f"the resolver did not settle {len(result.conflicts)} conflicted file(s)", "unresolved")
            if _branch(cwd) != branch_ref or _oid(cwd, "HEAD") != head:
                return rollback("the resolver left the merge of the base into the approved head")
            merging = _git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd, check=False)
            if merging.returncode != 0 or merging.stdout.strip() != tip.encode("ascii"):
                return rollback("the resolver left the merge of the base into the approved head")
            problem = _stage_resolution(cwd, result.conflicts, sizes)
            if problem:
                return rollback(problem, "unresolved")
            _git(["commit", "--no-edit", "-m", words], cwd)
        new_head = _oid(cwd, "HEAD")
        if not (_ancestor(cwd, tip, new_head) and _ancestor(cwd, approved_sha, new_head)):
            return rollback("the update does not descend from both the approved head and the base's tip")
        if check is not None:
            try:
                verified = bool(check(cwd))
            except Exception as error:
                return rollback(f"the merged tree check failed: {type(error).__name__}: {str(error)[:200]}")
            if not verified:
                return rollback("the merged tree did not pass its check")
        if _branch(cwd) != branch_ref or _oid(cwd, "HEAD") != new_head or _operation(cwd):
            return rollback("the checkout changed during verification")
        scope = rereview_files(cwd, tip, approved_sha, tip, new_head)
        pushed = _git(["push", "--porcelain", f"--force-with-lease=refs/heads/{branch}:{approved_sha}", "--",
                       remote, f"{new_head}:refs/heads/{branch}"], cwd, check=False)
        if pushed.returncode != 0:
            return rollback(f"the push was refused: {_detail(pushed)}")
    except (RuntimeError, OSError) as error:
        return rollback(str(error))
    result.status, result.new_head, result.rereview = "updated", new_head, scope
    if not scope:
        result.why = f"updated onto {tip[:12]}; the change's own edits are unchanged, so no file goes back for review"
        return result
    try:
        review(list(scope), approved_sha, new_head)
    except Exception as error:  # pushed, but not reviewed: said, and asked again with review_update
        result.status = "review_failed"
        result.why = (f"updated onto {tip[:12]} and pushed as {new_head[:12]}, but asking the review of {len(scope)} file(s) failed: "
                      f"{type(error).__name__}: {str(error)[:200]}; ask it again with review_update")
        return result
    result.reviewed = True
    result.why = f"updated onto {tip[:12]}; {len(scope)} file(s) changed and go back for review"
    return result
