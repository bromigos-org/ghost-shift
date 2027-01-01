"""Reading a repository whose home is the lab forge (docs/how-it-works.md,
"Reading a repository on the lab forge"): its commits, comparisons, trees,
files, branches and pull requests, by the names and in the shapes of the
GitHub client (agentlib/github.py), so a caller reads either the same way.

The forge is the source here. When it can't be asked, or its answer isn't
whole, the read raises a ForgeError, which is a GitHubError: every caller
holds that repository's work as it does when GitHub fails. GitHub is never
asked instead: its copy could be old.

Two repositories on the forge are one to the engine: the home, `<org>/<name>`,
and the engine's own fork of it, `<org>-work/<name>`, where the ghosts'
branches are. A pull request from that fork reads as one from the repository
itself, as on GitHub. Any other fork, or one of another name, stays foreign.

What Forgejo (15.0.13; tests/forge_proof.py asks a real one) answers
otherwise than GitHub, and what this does about it:

* `mergeable`. GitHub says null until it has worked it out. Forgejo never
  does: after a push to either side it goes on saying what was true before
  (up to 4.0 s in the proof), then false while it works, then the answer,
  and nothing in one answer says which of those it is. So it counts only for
  a head and a base this client already saw SETTLE_SECONDS before; until
  then it is None, and the planner asks again as it does with GitHub. That
  is a hint, not proof: a slower forge could still pass an old yes. It may
  start a merge, never authorise one. What authorises it is the forge's own
  check inside the merge call, which must name the head (`head_commit_id`):
  it refused a conflict it still called mergeable (tests/forge_proof.py).
* a draft. Forgejo says false of every one: None here (`mergeable_state`
  `draft`), never a conflict.
* a comparison's commits come newest first: oldest first here. It has no status, no count of how far behind and no patches,
  and its files are those of each commit, so one changed and changed back is
  among them. The status comes from comparing both ways, and the files from
  the two trees, at the merge base and at the head: the net change, as
  GitHub's. A rename is a file removed and one added.
* the lists of a pull request's files and commits don't say of which head
  they are, and a push may come between their pages. They are worked out
  here from the head and base the pull request itself names, which never
  change (`pull_files`), so they have no counts of lines and no patches.
* a commit's own list of files has no patches and calls some `unchanged`: left
  out, as nothing reads it.
* the `head` of a list of pull requests and the `since` of a list of commits
  are ignored without a word: both are applied here.
* a commit's `tree` names the commit itself: left out.
* a closed pull request's base is the branch's tip of today: its merge base
  here. A head whose branch is gone is named `refs/pull/N/head`: its branch's
  name here.
* times carry the server's own offset: UTC here, as GitHub writes them.
* the commits of a path nobody ever touched are a 404: none here.
* a repository the reader may not see is a 404, as a branch that isn't there
  is: a 404 counts only when the repository itself then answers.
* a branch with a slash in its name can't be named to the commit and tree
  reads, and a tree that isn't there is a 400: resolved first, and a 404.

A pull request here is asked for by its key (agentlib/pullkeys.py), never by
a number alone: the forge's 12 is not GitHub's.

`ask(path, params)` makes one GET of the forge's API and answers (status,
headers, the body's bytes), or raises OSError when there was no answer.

Standard library only.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import time
import urllib.parse
from datetime import datetime, timezone

from . import forgediff, pullkeys
from .github import GitHubError

__all__ = ["Forge", "ForgeError", "SETTLE_SECONDS", "WORK_SUFFIX"]

# The engine's fork of `<org>/<name>` is `<org>-work/<name>` (lab-infra docs/forgejo.md, "Working copies").
WORK_SUFFIX = "-work"
# The branches the engine makes, which are on that fork.
ENGINE_BRANCHES = ("agent/", "wip/", "candidate/", "builder/", "schedule-edit/", "schedule-draft/", "goals-draft/")
# `mergeable` counts for a head and base first seen this long ago. Within the planner's
# re-reads of an answer not worked out yet (planner.MERGEABLE_REREADS, 6 s).
SETTLE_SECONDS = 6.0
PAGE = 50                   # the most of anything the forge lists on a page
TREE_PAGE = 1000            # and of a tree
MOST_PAGES = 400
LIST_SECONDS = 60.0         # how long the list of every pull request answers for (`_all_pulls`)
MOST_BASES = 8              # commits a branch may leave the other side at, before the merge base is not looked for
MOST_DIFFED = 600           # files, old and new, a diff is made of
MOST_DIFFED_BYTES = 5_000_000       # and of one of them
_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_PULL_REF = re.compile(r"refs/pull/[0-9]+/head")


class _TooBig(Exception):
    """A file no diff is made of."""


class ForgeError(GitHubError):
    """The forge did not answer, or not in full. Status 0: no usable answer."""

    def __init__(self, status: int, path: str, message: str):
        super().__init__(status, "GET", path, message)
        self.args = (f"the lab forge, GET {path}: {status} {message}",)


def _utc(value):
    """Forgejo's time as GitHub writes one (`2026-12-22T07:06:28Z`); None for none, or its zero time."""
    if not isinstance(value, str) or not value or value.startswith("0001-"):
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if when.tzinfo else None


def _time(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if _utc(value) else None


def _when(commit: dict, path: str) -> str:
    """When it was committed. One that doesn't say is not an old one."""
    date = commit["commit"]["committer"]["date"]
    if date is None:
        raise ForgeError(0, path, "a commit without its time")
    return date


def _parents(commits: list) -> set:
    return {p["sha"] for c in commits for p in c["parents"]}


def _q(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


class Forge:
    def __init__(self, ask, org: str, clock=time.monotonic, people: dict | None = None, first: int = pullkeys.FIRST):
        """`people`: the forge's accounts the business knows by another name (a
        person's or the engine's on GitHub), each by its number: a login can
        be changed, and then taken by somebody else. `first`: the lowest number that
        is the forge's own; any below is GitHub's."""
        self._ask, self.org, self._clock, self._first = ask, org, clock, first
        self._people = {int(account): name for account, name in (people or {}).items()}
        self.calls = 0
        # (repository, number) -> the head and base last seen of it, and since when.
        self._stood: dict = {}
        # repository -> (when it was read, every pull request of it, oldest first) (`_all_pulls`).
        self._pulls: dict = {}

    # ------------------------------------------------------------ asking

    def _get(self, path: str, missing: tuple = (404,), /, **params) -> tuple:
        """(the answer, the headers in lower case). A status in `missing` is
        a ForgeError of 404, but only of a repository the forge shows: it
        says 404 too of one this reader may not see, and that would read as
        a branch nobody pushed."""
        self.calls += 1
        try:
            status, headers, raw = self._ask(path, {k: v for k, v in params.items() if v is not None})
        except OSError as error:
            raise ForgeError(0, path, f"no answer ({type(error).__name__})") from None
        where = "/".join(path.split("/")[:3])
        if status in missing:
            if path == where:
                raise ForgeError(0, path, "no such repository, or not one this reader may see")
            self._itself(where, self._get(where)[0])
            raise ForgeError(404, path, "not there")
        if status != 200:
            raise ForgeError(status, path, "refused")
        try:
            return json.loads(raw), {str(k).lower(): v for k, v in dict(headers).items()}
        except (ValueError, TypeError):
            raise ForgeError(0, path, "not an answer in full") from None

    @staticmethod
    def _itself(where: str, found) -> dict:
        """The answer about a repository, if it is of the one at `where`, in full."""
        if (not isinstance(found, dict) or f"repos/{found.get('full_name')}".lower() != where.lower() or not isinstance(found.get("default_branch"), str)
                or not found["default_branch"]):
            raise ForgeError(0, where, "another repository than the one asked for, or not in full")
        return found

    def _object(self, path: str, missing: tuple = (404,), /, **params) -> dict:
        found, _ = self._get(path, missing, **params)
        if not isinstance(found, dict):
            raise ForgeError(0, path, "an answer out of shape")
        return found

    def _list(self, path: str, name: str, most: int | None = None, /, **params) -> list:
        """The list whole, or its first `most`. How many there are is the
        forge's own count: a short page alone doesn't say it was the last.
        `name` is what each row is told apart by: one listed twice, or a
        count that moved between the pages, may hide one never listed."""
        out: list = []
        seen: set = set()
        counted = None
        for page in range(1, MOST_PAGES + 1):
            rows, headers = self._get(path, limit=PAGE, page=page, **params)
            total = str(headers.get("x-total-count") or "")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows) or not total.isdigit():
                raise ForgeError(0, path, "a list out of shape")
            seen.update(str(row.get(name)) for row in rows)
            out += rows
            if len(seen) != len(out) or counted not in (None, total):
                raise ForgeError(0, path, "the list changed while it was read")
            counted = total
            if most is not None and len(out) >= most:
                return out[:most]
            if len(out) == int(total):
                return out
            if len(rows) < PAGE or len(out) > int(total):
                raise ForgeError(0, path, f"the list ended at {len(out)} of {total}")
        raise ForgeError(0, path, f"more than {MOST_PAGES} pages")

    def _home(self, owner: str, repo: str) -> str:
        if str(owner).lower() != self.org.lower() or not _NAME.fullmatch(str(repo)) or repo in (".", ".."):
            raise ForgeError(0, f"{owner}/{repo}", "not a repository of this company")
        return f"repos/{self.org}/{repo}"

    def _work(self, owner: str, repo: str) -> str:
        self._home(owner, repo)
        return f"repos/{self.org}{WORK_SUFFIX}/{repo}"

    def _person(self, user):
        """Who it is, by the name the business gave that account, or
        `<login>@forge`: a login on the forge says nothing of who has it on GitHub."""
        login, account = (user.get("login"), user.get("id")) if isinstance(user, dict) else (None, None)
        return {"login": (self._people.get(account) if type(account) is int else None) or f"{login}@forge"} if login else None

    def _at(self, repo: str, number) -> int:
        """The number of a ticket or pull request here. One from before the
        repository moved is GitHub's, and asks for nothing."""
        if type(number) is not int or number < self._first:
            raise ForgeError(0, f"{repo}#{number}", "a number from before the repository moved here")
        return number

    def _moved(self, repo: str, number: int, kind: str) -> dict | None:
        """What GitHub said of one opened again here when its repository moved
        (agentlib/origins.py); None for one written here."""
        return None

    def _number(self, repo: str, key) -> int:
        """The same of a pull request, which may come by its key too."""
        if type(key) is int:
            return self._at(repo, key)
        if not isinstance(key, pullkeys.PullKey) or key.place != pullkeys.FORGE or key.repo.lower() != str(repo).lower():
            raise ForgeError(0, f"{repo} pull request", "asked for without a key that says it is this repository's on the forge")
        return key.number

    # ------------------------------------------------------------ the repository, its branches and commits

    def repo(self, owner: str, repo: str) -> dict:
        path = self._home(owner, repo)
        return self._itself(path, self._get(path)[0])

    def branch_sha(self, owner: str, repo: str, branch: str) -> str | None:
        """The branch's tip, or None. The engine's own branches are the fork's, never one of that name in the home."""
        where = (self._work if str(branch).startswith(ENGINE_BRANCHES) else self._home)(owner, repo)
        path = f"{where}/branches/{_q(branch)}"
        try:
            found = self._object(path)
        except ForgeError as error:
            if error.status == 404:
                return None
            raise
        sha = found["commit"].get("id") if isinstance(found.get("commit"), dict) else None
        if found.get("name") != branch or not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise ForgeError(0, path, "another branch than the one asked for, or with no commit")
        return sha

    def _sha(self, owner: str, repo: str, ref: str) -> str:
        """The commit `ref` is now: a commit, a branch, or HEAD."""
        if _SHA.fullmatch(str(ref)):
            return ref
        if ref == "HEAD":
            ref = self.repo(owner, repo)["default_branch"]
        sha = self.branch_sha(owner, repo, ref) if ref else None
        if sha is None:
            raise ForgeError(404, f"{repo} {ref}", "no such branch")
        return sha

    def _either(self, owner: str, repo: str, rest: str, missing: tuple = (404,), /, **params) -> dict:
        """What the home holds, or else the fork: a commit is in the home once it is in a pull request. Named by its sha, it is the same in both."""
        try:
            return self._object(f"{self._home(owner, repo)}/{rest}", missing, **params)
        except ForgeError as error:
            if error.status != 404:
                raise
        return self._object(f"{self._work(owner, repo)}/{rest}", missing, **params)

    def _commit(self, found: dict, path: str) -> dict:
        inner = found.get("commit")
        parents = found.get("parents")
        if (not _SHA.fullmatch(str(found.get("sha") or "")) or not isinstance(inner, dict) or not isinstance(parents, list)
                or not all(isinstance(p, dict) and _SHA.fullmatch(str(p.get("sha") or "")) for p in parents)):
            raise ForgeError(0, path, "a commit out of shape")

        def who(part):
            part = part if isinstance(part, dict) else {}
            return {"name": part.get("name"), "email": part.get("email"), "date": _utc(part.get("date"))}
        out = {"sha": found["sha"], "html_url": found.get("html_url"), "author": self._person(found.get("author")), "committer": self._person(found.get("committer")),
               "commit": {"author": who(inner.get("author")), "committer": who(inner.get("committer")), "message": str(inner.get("message") or "").rstrip("\n")},
               "parents": [{"sha": p["sha"]} for p in parents]}
        return out

    def commit(self, owner: str, repo: str, sha: str) -> dict:
        """One commit, by its sha, a branch or HEAD. Without its files: `compare` it with its parent for those."""
        sha = self._sha(owner, repo, sha)
        found = self._commit(self._either(owner, repo, f"git/commits/{sha}"), f"{repo} {sha}")
        if found["sha"] != sha:
            raise ForgeError(0, f"{repo} {sha}", "another commit than the one asked for")
        return found

    def commits_touching(self, owner: str, repo: str, path: str, most: int = 1) -> list[dict]:
        where = f"{self._home(owner, repo)}/commits"
        try:
            rows = self._list(where, "sha", most, path=path, stat="false", files="false", verification="false")
        except ForgeError as error:
            if error.status != 404:
                raise
            rows = []       # no commit of that path
        return [self._commit(c, where) for c in rows]

    def commits_since(self, owner: str, repo: str, since: str, most: int = 10) -> list[dict]:
        where = f"{self._home(owner, repo)}/commits"
        start = _utc(since)
        if start is None:
            raise ForgeError(0, where, "a time out of shape")
        found = [self._commit(c, where) for c in self._list(where, "sha", max(most, PAGE), stat="false", files="false", verification="false")]
        return [c for c in found if _when(c, where) >= start][:most]

    def path_changed_since(self, owner: str, repo: str, path: str, since: str) -> bool:
        start = _utc(since)
        if start is None:
            raise ForgeError(0, path, "a time out of shape")
        # A page of them, as a newest commit may carry an old date. Git's own `since`, which GitHub's is, gives up after five.
        return any([_when(c, path) >= start for c in self.commits_touching(owner, repo, path, PAGE)])

    # ------------------------------------------------------------ trees and files

    def _tree(self, owner: str, repo: str, sha: str, sizes: dict | None = None) -> dict:
        """Every entry but the folders of the commit's tree: path -> (type, mode, sha). `sizes`: takes each one's size."""
        out: dict = {}
        seen: set = set()
        read, counted = 0, None
        for page in range(1, MOST_PAGES + 1):
            found = self._either(owner, repo, f"git/trees/{sha}", (400, 404), recursive="true", per_page=TREE_PAGE, page=page)
            rows, total = found.get("tree"), found.get("total_count")
            if not isinstance(rows, list) or not isinstance(total, int) or found.get("sha") != sha:
                raise ForgeError(0, f"{repo} tree {sha}", "a tree out of shape")
            read += len(rows)
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"] or row.get("type") not in ("blob", "tree", "commit")
                        or not isinstance(row.get("mode"), str) or not _SHA.fullmatch(str(row.get("sha") or ""))):
                    raise ForgeError(0, f"{repo} tree {sha}", "a tree out of shape")
                seen.add(row["path"])
                if row.get("type") != "tree":
                    out[row["path"]] = (row.get("type"), row.get("mode"), row.get("sha"))
                    if sizes is not None:
                        sizes[row["path"]] = row.get("size")
            if len(seen) != read or counted not in (None, total):
                raise ForgeError(0, f"{repo} tree {sha}", "an entry listed twice, or a count that moved")
            counted = total
            # The forge says `truncated` of any tree of more than a page, on its last page too; of a smaller one it means a cut.
            if found.get("truncated") and total <= TREE_PAGE:
                raise ForgeError(0, f"{repo} tree {sha}", "a tree cut short")
            if read == total:
                return out
            if not rows or read > total:
                break
        raise ForgeError(0, f"{repo} tree {sha}", f"the tree ended at {read} entries")

    def tree_paths(self, owner: str, repo: str, ref: str) -> list[str]:
        return [path for path, (kind, _mode, _sha) in self._tree(owner, repo, self._sha(owner, repo, ref)).items() if kind == "blob"]

    def tree(self, owner: str, repo: str, sha: str) -> dict:
        """The whole tree at a commit, a branch or HEAD, without its folders: `tree`, each entry with its `path`, `type`, `sha` and `size`."""
        sizes: dict = {}
        found = self._tree(owner, repo, self._sha(owner, repo, sha), sizes)
        return {"tree": [{"path": path, "type": kind, "sha": blob, "size": sizes[path]} for path, (kind, _mode, blob) in found.items()]}

    def dir_list(self, owner: str, repo: str, path: str, ref: str | None = None) -> list[dict]:
        """What is in a folder: each `name`, `path`, `type` and `sha`. A 404 when it is not there."""
        where = f"{self._home(owner, repo)}/contents/{urllib.parse.quote(path)}"
        found, _ = self._get(where, ref=self._sha(owner, repo, ref or "HEAD"))
        if isinstance(found, dict):
            return []               # a file
        if not isinstance(found, list) or not all(isinstance(e, dict) and e.get("name") and e.get("path") == f"{path}/{e['name']}" and _SHA.fullmatch(str(e.get("sha") or "")) for e in found):
            raise ForgeError(0, where, "a folder out of shape")
        return [{name: entry.get(name) for name in ("name", "path", "type", "sha", "size")} for entry in found]

    def _content(self, owner: str, repo: str, path: str, ref: str) -> dict | None:
        try:
            sha = self._sha(owner, repo, ref)
            found = self._either(owner, repo, f"contents/{urllib.parse.quote(path)}", ref=sha)
        except ForgeError as error:
            if error.status == 404:
                return None
            raise
        asked = urllib.parse.parse_qs(urllib.parse.urlsplit(str(found.get("url") or "")).query).get("ref")
        if found.get("path") != path or asked != [sha]:
            raise ForgeError(0, path, "another file than the one asked for")
        return found

    def _bytes(self, owner: str, repo: str, found: dict, path: str) -> bytes:
        blob = found.get("sha")
        if not isinstance(found.get("content"), str):        # over the forge's limit for one: its blob
            found = dict(self._either(owner, repo, f"git/blobs/{_q(blob or '')}"), size=found.get("size"))
        try:
            data = base64.b64decode(found["content"], validate=False) if found.get("encoding") == "base64" else None
        except (binascii.Error, KeyError, TypeError, ValueError):
            data = None
        if data is None or len(data) != found.get("size"):
            raise ForgeError(0, path, "a file not in full")
        if hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest() != blob:
            raise ForgeError(0, path, "not the content its blob names")
        return data

    def blob(self, owner: str, repo: str, sha: str) -> dict:
        """What a tree's entry names, as GitHub gives it: `content` in base64, `size` and `sha`."""
        found = self._either(owner, repo, f"git/blobs/{_q(sha)}")
        data = self._bytes(owner, repo, {**found, "sha": sha}, sha)
        return {"sha": sha, "size": len(data), "encoding": "base64", "content": base64.b64encode(data).decode("ascii")}

    def file_text(self, owner: str, repo: str, path: str, ref: str) -> tuple[str | None, str | None]:
        found = self._content(owner, repo, path, ref)
        if found is None:
            return None, None
        if found.get("type") != "file":
            raise ForgeError(0, path, "not a file")
        return self._bytes(owner, repo, found, path).decode("utf-8"), found.get("sha")

    def files_many(self, owner: str, repo: str, ref: str, paths: list) -> dict:
        """GitHub's {path: its text at `ref`}, one by one here. A path with no file is left out."""
        found = {path: self.file_text(owner, repo, path, ref)[0] for path in dict.fromkeys(paths)}
        return {path: text for path, text in found.items() if text is not None}

    def file_bytes(self, owner: str, repo: str, path: str, ref: str, most: int) -> bytes | None:
        found = self._content(owner, repo, path, ref)
        if found is None or found.get("type") != "file" or not isinstance(found.get("size"), int) or found["size"] > most:
            return None
        return self._bytes(owner, repo, found, path)

    # ------------------------------------------------------------ comparisons

    def _between(self, owner: str, repo: str, base: str, head: str) -> list[dict]:
        """The commits of `head` that `base` has not, oldest first. Either may be on the fork alone."""
        home, work = self._home(owner, repo), self._work(owner, repo)
        forms = (f"{home}/compare/{base}...{head}", f"{home}/compare/{base}...{self.org}{WORK_SUFFIX}:{head}",
                 f"{work}/compare/{base}...{self.org}:{head}", f"{work}/compare/{base}...{head}")
        for path in forms:
            try:
                found = self._object(path)
            except ForgeError as error:
                if error.status != 404:
                    raise
                continue
            commits = found.get("commits")
            if not isinstance(commits, list) or found.get("total_commits") != len(commits):
                raise ForgeError(0, path, "a comparison not in full")
            commits = [self._commit(c, path) for c in reversed(commits)]
            names = {c["sha"] for c in commits}
            if commits and (len(names) != len(commits) or head not in names or base in names):
                raise ForgeError(0, path, "a comparison of other commits than those asked for")
            return commits
        raise ForgeError(404, forms[0], "no such commit")

    def _holds(self, owner: str, repo: str, whole: str, part: str) -> bool:
        """Is `part` in the history of `whole`? No commits between them is
        only half an answer: from `whole`'s side one must build on `part`."""
        return whole == part or (not self._between(owner, repo, whole, part) and part in _parents(self._between(owner, repo, part, whole)))

    def _merge_base(self, owner: str, repo: str, base: str, ahead: list, head: str) -> str:
        """Where the two sides part: the commit of the other side that the
        commits `ahead` build on, and of several the one that holds the rest."""
        if not ahead:
            return head
        own = {c["sha"] for c in ahead}
        left = sorted(_parents(ahead) - own)
        if not left or len(left) > MOST_BASES or not all(_SHA.fullmatch(str(sha)) for sha in left):
            raise ForgeError(0, f"{repo} {base}...{head}", "the merge base could not be told")
        for sha in left:
            if all(self._holds(owner, repo, sha, other) for other in left):
                # Were a commit missing from `ahead`, it would be here in the place of the real one: the other side must hold it.
                if self._holds(owner, repo, base, sha):
                    return sha
                break
        raise ForgeError(0, f"{repo} {base}...{head}", "the merge base could not be told")

    def compare(self, owner: str, repo: str, base: str, head: str, files: bool = True, whole: bool = True) -> dict:
        """GitHub's `compare/base...head`: `status`, `ahead_by`, `behind_by`,
        `total_commits`, `commits`, and with `files` the merge base and every
        file the head changed since it. No patches: a caller that needs one
        finds none, and says so. The merge base is what shows that no commit
        was left out; without `whole` or `files` it is not looked for."""
        asked = (base, head)
        base, head = self._sha(owner, repo, base), self._sha(owner, repo, head)
        ahead, behind = self._between(owner, repo, base, head), self._between(owner, repo, head, base)
        status = ("diverged" if behind else "ahead") if ahead else ("behind" if behind else "identical")
        # What one side has alone, the other neither has nor builds on.
        own = [{c["sha"] for c in side} for side in (ahead, behind)]
        if own[0] & (own[1] | _parents(behind)) or own[1] & _parents(ahead):
            raise ForgeError(0, f"{repo} {base}...{head}", "a comparison that contradicts itself")
        # Whoever has nothing of its own must be what the other builds on.
        if (status == "identical") != (base == head) or (status == "ahead" and base not in _parents(ahead)) or (status == "behind" and head not in _parents(behind)):
            raise ForgeError(0, f"{repo} {base}...{head}", "a comparison that contradicts itself")
        out = {"status": status, "ahead_by": len(ahead), "behind_by": len(behind), "total_commits": len(ahead), "commits": ahead}
        if files or whole:
            parted = self._merge_base(owner, repo, base, ahead, head)
            # The same from the other side, which so has all its commits too.
            if (not behind and parted != base) or parted != self._merge_base(owner, repo, head, behind, base):
                raise ForgeError(0, f"{repo} {base}...{head}", "a comparison that contradicts itself")
            out["merge_base_commit"] = {"sha": parted}
        if files:
            before, after = self._differs(owner, repo, parted, head) if ahead else ({}, {})
            out["files"] = [{"filename": path, "status": "added" if path not in before else "removed" if path not in after else "modified"}
                            for path in sorted(set(before) | set(after))]
        if any(name != sha and self._sha(owner, repo, name) != sha for name, sha in zip(asked, (base, head))):
            raise ForgeError(0, f"{repo} {asked[0]}...{asked[1]}", "a branch moved while it was compared")
        return out

    def _differs(self, owner: str, repo: str, old: str, new: str) -> tuple[dict, dict]:
        """The entries of either commit's tree that aren't the same in the other's."""
        before, after = self._tree(owner, repo, old), self._tree(owner, repo, new)
        return tuple({path: entry for path, entry in one.items() if other.get(path) != entry} for one, other in ((before, after), (after, before)))

    def compare_diff(self, owner: str, repo: str, base: str, head: str, max_bytes: int) -> tuple[str, bool]:
        """The diff from where the two part to `head`, as GitHub's `base...head`: (text, was it cut at `max_bytes`). A change of
        more files than MOST_DIFFED, or with one too big to be read, counts as cut: nobody has seen all of it."""
        base, head = self._sha(owner, repo, base), self._sha(owner, repo, head)
        sides = self._differs(owner, repo, self.compare(owner, repo, base, head, files=False)["merge_base_commit"]["sha"], head)
        if len({entry[2] for side in sides for entry in side.values()}) > MOST_DIFFED:
            return "", True

        def content(path: str, sha: str) -> bytes:
            blob = self._either(owner, repo, f"git/blobs/{sha}")
            if isinstance(blob.get("size"), int) and blob["size"] > MOST_DIFFED_BYTES:
                raise _TooBig(path)
            return self._bytes(owner, repo, {**blob, "sha": sha}, path)
        try:
            return forgediff.between(*sides, content, max_bytes)
        except _TooBig:
            return "", True
        except forgediff.Unmade as error:
            raise ForgeError(0, f"{repo} {base}...{head}", f"its diff could not be made: {error}") from error

    def behind_many(self, owner: str, repo: str, pairs: list) -> dict:
        """GitHub's many comparisons to a query, one by one here: {(base, head): how many commits the base has that the head lacks}."""
        return {(base, head): self.compare(owner, repo, base, head, files=False, whole=False)["behind_by"] for base, head in dict.fromkeys(pairs)}

    def compare_status(self, owner: str, repo: str, base: str, head: str) -> str:
        return self.compare(owner, repo, base, head, files=False, whole=False)["status"]

    # ------------------------------------------------------------ pull requests

    def _side(self, side, repo: str, path: str) -> dict:
        side = side if isinstance(side, dict) else {}
        where = side.get("repo") if isinstance(side.get("repo"), dict) else None
        full, ref, label = str((where or {}).get("full_name") or ""), str(side.get("ref") or ""), str(side.get("label") or "")
        if not _SHA.fullmatch(str(side.get("sha") or "")):
            raise ForgeError(0, path, "a pull request without its commits")
        if _PULL_REF.fullmatch(ref):
            ref = label         # its branch is gone; the label keeps the name
        real = full
        if full.lower() == f"{self.org}{WORK_SUFFIX}/{repo}".lower():
            full = f"{self.org}/{repo}"
        owner = full.split("/", 1)[0]
        return {"ref": ref, "label": f"{owner}:{ref}", "sha": side["sha"], "user": {"login": owner} if owner else None,
                "repo": {"full_name": full, "name": full.split("/", 1)[-1], "owner": {"login": owner}} if full else None, "forge_repo": real}

    def _pull(self, repo: str, found, path: str, alone: bool = False) -> dict:
        """A pull request in GitHub's shape, with its `place` and `key`. `alone`: asked for by itself, so with `mergeable`."""
        if not isinstance(found, dict) or not isinstance(found.get("number"), int) or found.get("state") not in ("open", "closed")\
                or not isinstance(found.get("draft"), bool) or not isinstance(found.get("merged"), bool) or not isinstance(found.get("labels"), list)\
                or not all(isinstance(label, dict) and label.get("name") for label in found["labels"]):
            raise ForgeError(0, path, "a pull request out of shape")
        number, still = self._at(repo, found["number"]), found["state"] == "open"
        out = {name: found.get(name) for name in ("number", "title", "body", "state", "html_url", "comments", "additions", "deletions", "changed_files")}
        out.update(place=pullkeys.FORGE, key=str(pullkeys.PullKey(pullkeys.FORGE, repo, number)), draft=found["draft"], merged=found["merged"],
                   user=self._person(found.get("user")), body=found.get("body") or "", auto_merge=None,
                   labels=[{"name": label["name"]} for label in self._labels(repo, found, path, alone)],
                   head=self._side(found.get("head"), repo, path), base=self._side(found.get("base"), repo, path),
                   merge_commit_sha=found.get("merge_commit_sha") or None, merged_by=self._person(found["merged_by"]) if found["merged"] and found.get("merged_by") else None, **{name: _utc(found.get(name)) for name in ("created_at", "updated_at", "closed_at", "merged_at")})
        moved = self._moved(repo, number, "pull")
        if moved is not None:
            out.update(user={"login": moved["author"]["login"]}, created_at=moved["created_at"])
        if out["base"]["forge_repo"].lower() != f"{self.org}/{repo}".lower():
            raise ForgeError(0, path, "a pull request into another repository")
        pair = (out["head"]["sha"], out["base"]["sha"])
        if alone and not any((p["number"], p["state"], p["head"]["sha"]) == (number, out["state"], out["head"]["sha"]) for p in self._pulls.get(repo, (0, ()))[1]):
            self._pulls.pop(repo, None)         # the kept list is older than this
        if not still:
            if not _SHA.fullmatch(str(found.get("merge_base") or "")):
                raise ForgeError(0, path, "a closed pull request without its merge base")
            out["base"]["sha"] = found["merge_base"]
        now, stood = self._clock(), self._stood.get((repo, number))
        if stood is None or stood[0] != pair:
            stood = self._stood[(repo, number)] = (pair, now)
        if alone:
            said = found.get("mergeable")
            if not still:
                out.update(mergeable=None, mergeable_state="unknown")
            elif out["draft"]:
                out.update(mergeable=None, mergeable_state="draft")
            elif not isinstance(said, bool) or now - stood[1] < SETTLE_SECONDS:
                out.update(mergeable=None, mergeable_state="unknown")
            else:
                out.update(mergeable=said, mergeable_state="clean" if said else "dirty")
        return out

    def _labels(self, repo: str, found: dict, path: str, alone: bool) -> list[dict]:
        """A pull request's labels, as the forge has them. agentlib/forgetickets.py knows who may give which."""
        return found["labels"]

    def pull(self, owner: str, repo: str, key) -> dict:
        path = f"{self._home(owner, repo)}/pulls/{self._number(repo, key)}"
        found = self._pull(repo, self._object(path), path, alone=True)
        if found["number"] != self._number(repo, key):
            raise ForgeError(0, path, "another pull request than the one asked for")
        return found

    def pull_conflicts(self, owner: str, repo: str) -> dict:
        """GitHub's {number: CONFLICTING, MERGEABLE or UNKNOWN} for every open pull request, each asked for by itself, since the
        forge's list doesn't say. UNKNOWN until its answer counts (`mergeable` above). DRAFT: the forge never says it of one."""
        words = {True: "MERGEABLE", False: "CONFLICTING", None: "UNKNOWN"}
        found = {p["number"]: self.pull(owner, repo, p["number"]) for p in self.open_pulls(owner, repo)}
        return {number: "DRAFT" if p["mergeable_state"] == "draft" else words[p["mergeable"]] for number, p in found.items()}

    def _all_pulls(self, owner: str, repo: str) -> list[dict]:
        """Every pull request of the repository, oldest first: read at most
        once in LIST_SECONDS, since the forge can't list one branch's. A
        caller about to act reads fresh (`forget_pulls`). Oldest first, one opened while the
        pages are read comes at the end and moves none of them."""
        path = f"{self._home(owner, repo)}/pulls"
        now = self._clock()
        if repo not in self._pulls or now - self._pulls[repo][0] >= LIST_SECONDS:
            self._pulls[repo] = (now, [self._pull(repo, p, path) for p in self._list(path, "number", state="all", sort="oldest")])
        return self._pulls[repo][1]

    def forget_pulls(self) -> None:
        self._pulls.clear()

    def pulls_for_branch(self, owner: str, repo: str, branch: str, state: str = "all") -> list[dict]:
        """The branch's pull requests, newest first: the repository's own or its fork's, never a stranger's branch of the same name."""
        own = f"{self.org}/{repo}".lower()
        return [json.loads(json.dumps(p)) for p in reversed(self._all_pulls(owner, repo)) if p["head"]["ref"] == branch and state in ("all", p["state"])
                and ((p["head"]["repo"] or {}).get("full_name") or "").lower() == own]

    def open_pulls(self, owner: str, repo: str) -> list[dict]:
        path = f"{self._home(owner, repo)}/pulls"
        rows = self._list(path, "number", state="open")
        # One closed and one opened between two pages leave the count as it was and hide a third.
        if len(rows) > PAGE and {p["number"] for p in rows} != {p["number"] for p in self._list(path, "number", state="open")}:
            raise ForgeError(0, path, "the list changed while it was read")
        return [self._pull(repo, p, path) for p in rows]

    def closed_pulls(self, owner: str, repo: str) -> list[dict]:
        path = f"{self._home(owner, repo)}/pulls"
        return [self._pull(repo, p, path) for p in self._list(path, "number", 100, state="closed", sort="recentupdate")]

    def _changed(self, owner: str, repo: str, key, head: str | None, files: bool) -> dict:
        """The comparison of the two commits a pull request is between.
        `head`: the one the caller decides about; any other is an error, and
        so is a pull request that moved while they were read."""
        found = self.pull(owner, repo, key)
        sides = (found["base"]["sha"], found["head"]["sha"])
        if head is not None and sides[1] != head:
            raise ForgeError(0, str(key), "its head is not the one asked about: it was pushed to")
        made = self.compare(owner, repo, *sides, files=files)
        after = self.pull(owner, repo, key)
        if (after["base"]["sha"], after["head"]["sha"]) != sides:
            raise ForgeError(0, str(key), "the pull request or its base moved while it was read")
        return made

    def pull_files(self, owner: str, repo: str, key, max_pages: int = 40, head: str | None = None) -> list[dict]:
        """Every file the pull request changes: what its head changed since it
        left its base, from those two commits. All of them or an error,
        whatever `max_pages` (the GitHub client's) says. A rename is the old
        file `removed` and the new one `added`. A caller that decides on them
        names the `head` it read."""
        return self._changed(owner, repo, key, head, True)["files"]

    def pull_commits(self, owner: str, repo: str, key, max_pages: int = 3, head: str | None = None) -> list[dict]:
        """Its commits, oldest first: all, and of `head`, as `pull_files`."""
        return self._changed(owner, repo, key, head, False)["commits"]
