"""The shift doctor's client: each repository asked for where it lives, by the
addresses the doctor writes (docs/shift-doctor.md, "A repository on the lab
forge").

scripts/doctor.py asks GitHub by address (`get("repos/o/r/actions/runs")`),
about a hundred times. `by_address` stands in front of the one client for both
homes (agentlib/homes.py) and turns the addresses of a repository that moved
into the read of that name. While nothing has moved it gives the client back
as it is, and every request is the one it was.

What isn't in the table below, a question put in a way it doesn't know, and a
list the forge ended early are errors, as a read GitHub refused. The collector
notes those as not read. Nothing here guesses, and nothing here writes.

Standard library only.
"""

from __future__ import annotations

import base64
import posixpath
import re
import urllib.parse

from .forgeread import ForgeError
from .github import GitHubError
from .homes import on_forge

__all__ = ["by_address", "folder"]

_COMMIT = re.compile(r"[0-9a-f]{40}")
_PATH = re.compile(r"/*repos/([^/?#]+)/([^/?#]+)/([^?#]+)")


def by_address(gh):
    """`gh` itself, unless it is the client in front of both homes."""
    return ByAddress(gh) if callable(getattr(type(gh), "lives_on_forge", None)) else gh


def folder(gh, org: str, repo: str, path: str, ref: str | None = None):
    """What is in a folder. An address doesn't say whether it is a file's or a folder's, and the forge is asked for each by its own read."""
    if on_forge(gh, repo):
        return gh.dir_list(org, repo, path, ref)
    return gh.get(f"repos/{org}/{repo}/contents/{path}", **({"ref": ref} if ref else {}))


def _known(asked: dict, *names) -> None:
    """Every part of the question is one the answer is held to."""
    left = sorted(set(asked) - set(names))
    if left:
        raise ForgeError(0, "", "the lab forge can't be asked with " + ", ".join(left))


class ByAddress:
    def __init__(self, gh):
        self._gh = gh

    def __getattr__(self, name):
        return getattr(self._gh, name)

    def _moved(self, path):
        """(owner, repository, the rest) of a repository that moved, or None."""
        found = _PATH.fullmatch(str(path))
        return found.groups() if found and on_forge(self._gh, found.group(2)) else None

    def get(self, path: str, **params):
        moved = self._moved(path)
        if moved is None:
            return self._gh.get(path, **params)
        return self._answer(moved, path, params)

    def _answer(self, moved: tuple, path: str, params: dict):
        kind, rows = self._asked(moved, path, params, 1)
        return {kind: rows} if kind else rows

    def request(self, method: str, path: str, params: dict | None = None, body=None):
        moved = self._moved(path) if method == "GET" and body is None else None
        if moved is None:
            return self._gh.request(method, path, params, **({} if body is None else {"body": body}))
        return self._answer(moved, path, params or {})          # (a file's commits are asked for by a `path` too)

    def paginate(self, path: str, params: dict | None = None, key: str | None = None, max_pages: int = 50) -> list:
        moved = self._moved(path)
        if moved is None:
            return self._gh.paginate(path, params, **({"key": key} if key else {}), max_pages=max_pages)
        kind, rows = self._asked(moved, path, {"per_page": 100, **(params or {})}, max_pages)
        if kind != (key or "") or not isinstance(rows, list):
            raise ForgeError(0, str(path), "asked for as another kind of list than it is")
        return rows

    def _asked(self, moved: tuple, path: str, params: dict, pages: int) -> tuple:
        """(the key GitHub's answer has its rows under, or ''; the answer)."""
        params = {name: value for name, value in params.items() if value is not None}
        for shape, read in _TABLE:
            found = shape.fullmatch(moved[2])
            if found:
                try:
                    return read(self._gh, moved[:2], [urllib.parse.unquote(part) for part in found.groups()], params, pages)
                except ForgeError as error:
                    if error.path:
                        raise
                    raise ForgeError(error.status, str(path), error.message) from None
        raise ForgeError(0, str(path), "the repository lives on the lab forge, and nothing there answers this address")


# ------------------------------------------------------------ the table
# Each: (client, (owner, repository), the address's parts, the question, how many pages) -> (key, answer).

def _file(gh, where, parts, asked, _pages):
    _known(asked, "ref")
    ref = str(asked.get("ref") or "HEAD")
    text, blob = gh.file_text(*where, parts[0], ref)
    if text is None:
        # No such file, or nothing there at all: a repository or a branch that isn't found is not read (ForgeError), and only a file missing
        # from one that is there gets GitHub's own answer for it.
        branch = gh.repo(*where)["default_branch"] if ref == "HEAD" or _COMMIT.fullmatch(ref) else ref
        if not gh.branch_sha(*where, branch):
            raise ForgeError(404, parts[0], "Branch not found")
        raise GitHubError(404, "GET", parts[0], "Not Found")
    return "", {"type": "file", "path": parts[0], "name": posixpath.basename(parts[0]), "sha": blob, "encoding": "base64",
                "content": base64.b64encode(text.encode("utf-8")).decode("ascii")}


def _tree(gh, where, parts, asked, _pages):
    _known(asked, "recursive")
    if not asked.get("recursive"):
        raise ForgeError(0, "", "only a whole tree is read there")
    return "", gh.tree(*where, parts[0])


def _blob(gh, where, parts, asked, _pages):
    _known(asked)
    return "", gh.blob(*where, parts[0])


def _branch(gh, where, parts, asked, _pages):
    _known(asked)
    sha = gh.branch_sha(*where, parts[0])
    if not sha:
        raise ForgeError(404, parts[0], "Branch not found")
    return "", {"name": parts[0], "commit": {"sha": sha}}


def _compare(gh, where, parts, asked, _pages):
    """`per_page` 1 asks how far apart the two are, and is spared the files."""
    _known(asked, "per_page", "page")
    each, page = int(asked.get("per_page") or 0), int(asked.get("page") or 1)
    found = dict(gh.compare(*where, *parts, files=each != 1, whole=each != 1))
    if each:
        found["commits"] = (found.get("commits") or [])[each * (page - 1):each * page]
    return "", found


def _commits(gh, where, _parts, asked, _pages):
    _known(asked, "path", "per_page")
    if not asked.get("path"):
        raise ForgeError(0, "", "a branch's commits are asked for by `commits_since`")
    return "", gh.commits_touching(*where, str(asked["path"]), int(asked.get("per_page") or 30))


def _pull(gh, where, parts, asked, _pages):
    _known(asked)
    return "", gh.pull(*where, int(parts[0]))


def _pulls(gh, where, _parts, asked, _pages):
    """The pull requests from one branch: what the doctor asks by address."""
    _known(asked, "state", "head", "per_page")
    owner, _, branch = str(asked.get("head") or "").partition(":")
    if owner.lower() != where[0].lower() or not branch:
        raise ForgeError(0, "", "a list of pull requests is asked for by its own name")
    return "", gh.pulls_for_branch(*where, branch, state=str(asked.get("state") or "open"))


def _issue(gh, where, parts, asked, _pages):
    _known(asked)
    return "", gh.issue(*where, int(parts[0]))


def _issues(gh, where, _parts, asked, pages):
    _known(asked, "state", "labels", "since", "creator", "per_page")
    rows = gh.issues(*where, labels=asked.get("labels"), state=str(asked.get("state") or "open"), since=asked.get("since"))
    if asked.get("creator"):
        rows = [row for row in rows if (row.get("user") or {}).get("login") == asked["creator"]]
    return "", rows[:pages * int(asked.get("per_page") or 30)]


def _comments(gh, where, parts, asked, _pages):
    _known(asked, "since", "per_page")
    return "", gh.comments(*where, int(parts[0]), since=asked.get("since"))


def _runs(gh, where, parts, asked, pages):
    """The newest runs. Fewer than were asked for, when there are more, is an error: the caller would take them for all."""
    _known(asked, "created", "status", "event", "branch", "per_page", "page")
    asked = dict(asked)
    page, each = int(asked.pop("page", 1)), int(asked.setdefault("per_page", 30))
    last = page + pages - 1
    rows, whole = gh.runs_list(*where, workflow=parts[0] if parts else None, max_pages=last, **asked)
    if not whole and len(rows) < last * each:
        raise ForgeError(0, "", f"the list of runs ended at {len(rows)}, and there are more")
    return "workflow_runs", rows[each * (page - 1):]


def _run(gh, where, parts, asked, _pages):
    _known(asked)
    return "", gh.workflow_run(*where, int(parts[0]))


def _jobs(gh, where, parts, asked, pages):
    _known(asked, "filter", "per_page")
    return "jobs", gh.jobs_list(*where, int(parts[0]), max_pages=pages, filter=str(asked.get("filter") or "latest"))


def _notes(gh, where, parts, asked, _pages):
    """A job's annotations, by its number: a check's own is another one there (below zero), and is refused."""
    _known(asked, "per_page")
    return "", gh.job_said(*where, int(parts[0]))["notes"]


def _workflows(gh, where, _parts, asked, _pages):
    """The workflow files on the default branch. The forge doesn't say whether one is switched off, so neither does this: `state` is `unknown`."""
    _known(asked, "per_page")
    return "workflows", [_flow(path) for path in gh.workflow_paths(*where, "HEAD")]


def _workflow(gh, where, parts, asked, _pages):
    _known(asked)
    found = next((path for path in gh.workflow_paths(*where, "HEAD") if posixpath.basename(path) == parts[0]), None)
    return "", _flow(found) if found else {"id": parts[0], "path": "", "name": parts[0], "state": "deleted"}


def _flow(path: str) -> dict:
    name = posixpath.basename(path)
    return {"id": name, "path": path, "name": name, "state": "unknown"}


_TABLE = tuple((re.compile(shape), read) for shape, read in (
    (r"contents/([^?#]+)", _file),
    (r"git/trees/([^/]+)", _tree),
    (r"git/blobs/([0-9a-f]{40})", _blob),
    (r"branches/([^?#]+)", _branch),
    (r"compare/([^/]+?)\.\.\.([^/]+)", _compare),
    (r"commits", _commits),
    (r"pulls", _pulls),
    (r"pulls/([0-9]+)", _pull),
    (r"issues", _issues),
    (r"issues/([0-9]+)", _issue),
    (r"issues/([0-9]+)/comments", _comments),
    (r"actions/runs", _runs),
    (r"actions/workflows/([A-Za-z0-9_.-]+)/runs", _runs),
    (r"actions/runs/([0-9]+)", _run),
    (r"actions/runs/([0-9]+)/jobs", _jobs),
    (r"check-runs/([0-9]+)/annotations", _notes),
    (r"actions/workflows", _workflows),
    (r"actions/workflows/([A-Za-z0-9_.-]+)", _workflow),
))
