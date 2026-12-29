"""The tick's reads of the lab forge (docs/security.md, "The forge's token",
"What else the broker does with that account").

The Plan reads a repository whose home is the lab forge from the forge
(agentlib/forgeread.py). The lab's network lets the broker reach the forge,
not the tick, so the tick's job asks here: `POST /v1/forge/read`
`{"schema": 1, "path": "repos/<owner>/<name>...", "params": {...}}`. The
caller is held to the tick's job by its identity token (broker.py `_tick`);
this holds what it may ask:

  * a GET, and one of READS: the repository, a branch, a commit, commits, a
    tree, a file, a blob, a comparison, pull requests, one pull request, its
    files and its commits; its tickets, one ticket, that one's comments and
    timeline, every ticket's comments, its labels and its milestones. A parameter not named there, or of another shape,
    is refused, never dropped;
  * of a repository of the identity token's own owner, or of the engine's fork
    of it (`<owner>-work`);
  * as the forge's user `ghost-reviewer`, which sees the ghosts' team's
    repositories alone and is no admin (Forgejo's `Sudo`), so a path this list
    got wrong would still read nothing a ghost can't.

It answers what the forge did: `{"schema": 1, "status", "total", "answer"}`,
`total` being the forge's count of a list. The log has the kind of read and
the repository, never a path or an answer.

Standard library only.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import forgewake  # beside this file

__all__ = ["READ_ROUTE", "MAX_READ_BODY", "MAX_READ_ANSWER", "READER", "Read", "parse", "fetch"]

READ_ROUTE = "/v1/forge/read"
MAX_READ_BODY = 8 * 1024
MAX_READ_ANSWER = 16 * 1024 * 1024          # a file the forge gives whole is at most 10 MiB, base64
MAX_REFUSAL = 64 * 1024
READ_SECONDS = 30
READER = "ghost-reviewer"
_NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
_SHA = r"[0-9a-f]{40}"
_PATH_RE = re.compile(rf"repos/({_NAME})/({_NAME})((?:/[\x21-\x7e]{{1,4000}})?)")
_COUNT, _PAGE, _FLAG = re.compile(r"[1-9][0-9]{0,3}"), re.compile(r"[1-9][0-9]{0,5}"), re.compile(r"true|false")
_TIME = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_ENCODED = r"(?:[A-Za-z0-9_.~-]|%[0-9A-F]{2})"
_LIST = {"limit": _COUNT, "page": _PAGE}
_BRIEF = {"stat": _FLAG, "files": _FLAG, "verification": _FLAG}
# What may be read: its name for the log, what follows the repository, and its parameters.
READS = (
    ("repo", re.compile(r""), {}),
    ("branch", re.compile(rf"/branches/{_ENCODED}{{1,400}}"), {}),
    ("commit", re.compile(rf"/git/commits/{_SHA}"), {}),
    ("commits", re.compile(r"/commits"), {**_LIST, **_BRIEF, "path": re.compile(r"[^\x00-\x1f\x7f\ud800-\udfff]{1,1000}")}),
    ("tree", re.compile(rf"/git/trees/{_SHA}"), {"recursive": _FLAG, "per_page": _COUNT, "page": _PAGE}),
    ("contents", re.compile(rf"/contents(?:/{_ENCODED}{{1,1000}}){{1,60}}"), {"ref": re.compile(_SHA)}),
    ("blob", re.compile(rf"/git/blobs/{_SHA}"), {}),
    ("compare", re.compile(rf"/compare/{_SHA}\.\.\.(?:({_NAME}):)?{_SHA}"), {}),
    ("pulls", re.compile(r"/pulls"), {**_LIST, "state": re.compile(r"open|closed|all"), "sort": re.compile(r"oldest|recentupdate")}),
    ("pull", re.compile(r"/pulls/[1-9][0-9]{0,9}"), {}),
    ("pull_files", re.compile(r"/pulls/[1-9][0-9]{0,9}/files"), _LIST),
    ("pull_commits", re.compile(r"/pulls/[1-9][0-9]{0,9}/commits"), {**_LIST, **_BRIEF}),
    ("issues", re.compile(r"/issues"), {**_LIST, "state": re.compile(r"open|closed|all"), "type": re.compile(r"issues|pulls"), "sort": re.compile(r"recentupdate"),
                                         "labels": re.compile(r"[^\x00-\x1f\x7f\ud800-\udfff]{1,500}"), "since": _TIME}),
    ("issue", re.compile(r"/issues/[1-9][0-9]{0,9}"), {}),
    ("issue_comments", re.compile(r"/issues/[1-9][0-9]{0,9}/comments"), {}),
    ("timeline", re.compile(r"/issues/[1-9][0-9]{0,9}/timeline"), {}),
    ("comments", re.compile(r"/issues/comments"), {"since": _TIME}),
    ("labels", re.compile(r"/labels"), _LIST),
    ("statuses", re.compile(rf"/commits/{_SHA}/statuses"), {**_LIST, "sort": re.compile(r"oldest")}),
    ("runs", re.compile(r"/actions/runs"), {**_LIST, "head_sha": re.compile(_SHA), "event": re.compile(r"[a-z_]{1,40}"), "status": re.compile(r"[a-z]{1,20}"),
                                              "workflow_id": re.compile(r"[A-Za-z0-9_.-]{1,200}"), "ref": re.compile(r"refs/heads/[^\x00-\x20\x7f\ud800-\udfff]{1,400}")}),
    ("run", re.compile(r"/actions/runs/[1-9][0-9]{0,17}"), {}),
    ("tasks", re.compile(r"/actions/tasks"), _LIST),
    ("milestones", re.compile(r"/milestones"), {**_LIST, "state": re.compile(r"open")}),
)

# What a run's pass of each kind may read (runpass.py KINDS), as GitHub's token with the right named beside it: a job asks
# for what its token there has, and no more. The repository itself with each, as GitHub gives it with any.
PASS_KINDS = {
    "forge_read": frozenset(kind for kind, _shape, _allowed in READS),                                                       # contents, issues, pull-requests, checks, statuses, actions
    "forge_tickets": frozenset(("repo", "issues", "issue", "issue_comments", "timeline", "comments", "labels", "milestones")),   # issues
    "forge_pulls": frozenset(("repo", "pulls", "pull", "pull_files", "pull_commits")),                                       # pull-requests
    "forge_code": frozenset(("repo", "branch", "commit", "commits", "tree", "contents", "blob", "compare")),                 # contents
}


def run_read(repository: str, run_id: str) -> "Read":
    """A run of the forge's own, by the number its identity token names: for the broker alone (broker.py `_run_ended`),
    never on the route's list (a kind of that list may be called `run`)."""
    owner, name = repository.split("/", 1)
    return Read("run_read", name, f"repos/{owner}/{name}/actions/runs/{int(run_id)}")


class Read:
    """One read, held to the list: its kind, its repository's name and the address on the forge."""

    def __init__(self, kind: str, repo: str, target: str):
        self.kind, self.repo, self.target = kind, repo, target
        # What the forge may say of it: the thing, or that it isn't there (400 of a tree). All else is the forge's trouble.
        self.answers = {"tree": (200, 404, 400), "run_read": (200,)}.get(kind, (200, 404))


def climbs(rest: str) -> bool:
    """Does any part of the path, once decoded, leave its place?"""
    for part in rest.split("/"):
        decoded = urllib.parse.unquote(part)
        if decoded in (".", "..") or any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in decoded) or any(piece in (".", "..") for piece in decoded.split("/")):
            return True
    return False


def parse(document, owner: str) -> Read | None:
    """The read a request asks for, or None: not on the list, or not of `owner`'s."""
    if not isinstance(document, dict) or set(document) - {"schema", "path", "params"} or type(document.get("schema")) is not int or document["schema"] != 1:
        return None
    path, params = document.get("path"), document.get("params", {})
    if not isinstance(path, str) or not isinstance(params, dict) or not owner:
        return None
    found = _PATH_RE.fullmatch(path)
    ours = {owner.lower(), f"{owner}{forgewake.WORK_SUFFIX}".lower()}
    if found is None or found.group(1).lower() not in ours or found.group(2) in (".", "..") or climbs(found.group(3)):
        return None
    for kind, shape, allowed in READS:
        match = shape.fullmatch(found.group(3))
        if match is None:
            continue
        if kind == "compare" and match.group(1) and match.group(1).lower() not in ours:
            return None
        asked = {}
        for name, value in params.items():
            value = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
            if name not in allowed or not isinstance(value, str) or not allowed[name].fullmatch(value):
                return None
            asked[name] = value
        return Read(kind, found.group(2), path + ("?" + urllib.parse.urlencode(asked) if asked else ""))
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def fetch(url: str, headers: dict, timeout: float = READ_SECONDS) -> tuple:
    """(status, the forge's count of a list or '', the answer's bytes) of a GET; raises OSError without an answer. No proxy, no redirects."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, method="GET", headers=headers), timeout=timeout) as response:
            raw, said = response.read(MAX_READ_ANSWER + 1), response.headers.get("Content-Length")
            if said is not None and len(raw) <= MAX_READ_ANSWER and str(len(raw)) != said:
                raise OSError("cut short")
            return response.status, response.headers.get("X-Total-Count") or "", raw
    except urllib.error.HTTPError as error:
        with error:
            try:
                raw, said = error.read(MAX_REFUSAL + 1), error.headers.get("Content-Length")
                if len(raw) > MAX_REFUSAL or (said is not None and str(len(raw)) != said):
                    raise OSError("cut short")
                return error.code, "", raw
            except (http.client.HTTPException, OSError):
                raise OSError("cut short") from None
    except (urllib.error.URLError, http.client.HTTPException, ValueError, TimeoutError) as error:
        raise OSError(type(error).__name__) from None


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def not_there(asked: Read, status: int, raw: bytes) -> bool:
    """Whether the forge said, in its own words, that what was asked for isn't
    there (as a real 15.0.13 says it): a 404 in its error's shape, not one of
    something before it; or of a tree, a 400 that names the very commit."""
    try:
        said = json.loads(raw)
        ours = isinstance(said["message"], str) and said["url"].endswith("/api/swagger")
        if status == 400:
            sha = asked.target.split("?", 1)[0].rsplit("/", 1)[1]
            return ours and asked.kind == "tree" and said["message"] == f"sha not found [{sha}]"
        return ours and status == 404
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return False


def is_reader(status: int, raw: bytes) -> bool:
    """Whether the forge's answer to `user` names READER: so it knows the
    account it was asked as, and its "not there" is about the repository."""
    try:
        return status == 200 and json.loads(raw).get("login") == READER
    except (ValueError, AttributeError, RecursionError):
        return False


# What an answer of each kind has, and what of it is a list: an error, or an answer to something else, has not.
_SHAPES = {"repo": ("full_name", str), "branch": ("name", str), "commit": ("sha", str), "tree": ("tree", list), "contents": ("path", str), "blob": ("sha", str),
           "compare": ("commits", list), "pull": ("number", int), "commits": ("sha", str), "pulls": ("number", int), "pull_files": ("filename", str), "pull_commits": ("sha", str),
           "issues": ("number", int), "issue": ("number", int), "issue_comments": ("id", int), "timeline": ("id", int), "comments": ("id", int), "labels": ("name", str), "milestones": ("title", str),
           "statuses": ("id", int), "runs": ("workflow_runs", list), "run": ("status", str), "tasks": ("workflow_runs", list),
           "run_read": ("status", str)}         # the broker's own (`run_read`)
_LISTS = ("commits", "pulls", "pull_files", "pull_commits", "issues", "issue_comments", "timeline", "comments", "labels", "milestones", "statuses")


def _shaped(kind: str, found) -> bool:
    name, sort = _SHAPES[kind]
    rows = found if kind in _LISTS or (kind == "contents" and isinstance(found, list)) else [found]
    return isinstance(rows, list) and all(isinstance(row, dict) and isinstance(row.get(name), sort) for row in rows)


def answer(kind: str, status: int, total: str, raw: bytes) -> bytes | None:
    """The route's answer, or None when the forge's isn't one in full."""
    if len(raw) > MAX_READ_ANSWER:
        return None
    if status != 200:
        raw = b"null"
    try:
        found = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None
    if status == 200 and found is None and kind in _LISTS and total == "0":
        found, raw = [], b"[]"          # 15.0.13's word for a list with nothing in it: the timeline of a ticket nothing happened to yet
    if status == 200 and not _shaped(kind, found):
        return None
    total = total if re.fullmatch(r"[0-9]{1,12}", total) else ""
    return b'{"schema":1,"status":%d,"total":"%s","answer":%s}' % (status, total.encode(), raw)
