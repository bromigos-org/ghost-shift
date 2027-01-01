"""The door to the lab's forge for a sandbox's broker (docs/security.md,
"The door for the sandbox's broker").

The forge's engine account is an admin's. A sandbox's broker that works on
the same forge would need that account's password in one more pod. It gets
this instead: a port of the broker that holds the account. The sandbox's
broker sends the requests it would send the forge here, with a token of its
pod in the password's place. The door asks Kubernetes whose token that is,
each time, holds the request to a fixed list, and sends the forge a request
of its own making, with the account.

What is on the list is a whole request: the method, the path, each parameter
and each field of the body. Anything else is a refusal, never something left
out. It is of the repositories the configuration names and their working
copies, and of nothing else: the repository's part of a path is never the
caller's but the configuration's, and what follows it matches the list from
end to end, read as the forge will read it. So a `..`, an encoded slash, a
fork, a transfer or a rename has no way through, and an answer that sends
elsewhere (a redirect) is not followed and not passed on.

It makes no token and takes none back: what a run needs to read or push code
is not asked for here (docs/security.md says who gives it). So a sandbox's
broker that uses the door has the forge's API alone, no git.

Off without its file (BROKER_FORGE_DOOR_CONFIG, /config/forge-door.json); the
port isn't opened then. After `until` it answers nothing any more.

Standard library only.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import forgereads  # beside this file
import forgetokens  # beside this file
import forgewake  # beside this file

__all__ = ["DoorConfig", "DoorConfigError", "parse_door_config", "Door", "address_ok", "through", "LIMITS", "PORT"]

PORT = "8094"
ENGINE = "forge-engine"
LIMITS = {"request_seconds": 15.0, "idle_seconds": 5.0, "max_connections": 24, "max_per_source": 24}
MAX_BODY = 256 * 1024
FORGE_SECONDS = 20
_API = "/api/v1"
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_LABEL_RE = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")
_FILE_RE = re.compile(r"[A-Za-z0-9_-]{1,60}\.ya?ml")
_INPUT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,60}")
_GHOST_RE = re.compile(r"ghost-[a-z0-9-]{1,40}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_NUMBER = r"([1-9][0-9]{0,9})"


class DoorConfigError(ValueError):
    pass


@dataclass(frozen=True)
class DoorConfig:
    business: str                # whose forge and whose account
    repositories: tuple          # owner/name, as the forge writes them; their working copies come with them
    workflows: dict              # the files a start may name, each with the inputs it may give
    ghosts: tuple                # the forge users it may act as
    namespace: str               # the caller: its ServiceAccount, and the audience its token was made for
    service_account: str
    audience: str
    until: str                   # the last day (UTC) it answers

    @property
    def ends_at(self) -> float:
        return (datetime.strptime(self.until, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)).timestamp()


def parse_door_config(text: str, businesses) -> DoorConfig:
    """`{"business", "repositories", "workflows", "ghosts", "caller":
    {"namespace", "service_account", "audience"}, "until"}`, every one of
    them; a mistake stops the broker."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise DoorConfigError(f"not JSON: {error}") from None
    wanted, caller = {"business", "repositories", "workflows", "ghosts", "caller", "until"}, {"namespace", "service_account", "audience"}
    if not isinstance(data, dict) or set(data) != wanted or not isinstance(data["caller"], dict) or set(data["caller"]) != caller:
        raise DoorConfigError(f"an object with {', '.join(sorted(wanted))}; caller: {', '.join(sorted(caller))}")
    if data["business"] not in businesses:
        raise DoorConfigError("business: not a business of this broker")

    def listed(name: str, pattern, most: int) -> tuple:
        value = data[name]
        if not isinstance(value, list) or not 0 < len(value) <= most or not all(isinstance(v, str) and pattern.fullmatch(v) for v in value):
            raise DoorConfigError(f"{name}: a list of 1 to {most}")
        return tuple(value)
    repositories = listed("repositories", _REPOSITORY_RE, 5)
    if any(r.split("/")[0].lower().endswith(forgewake.WORK_SUFFIX) for r in repositories):
        raise DoorConfigError("repositories: a working copy comes with its repository")
    who = data["caller"]
    if not all(isinstance(who[k], str) for k in caller) or not _LABEL_RE.fullmatch(who["namespace"]) or not _LABEL_RE.fullmatch(who["service_account"]) \
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{7,62}", who["audience"]):
        raise DoorConfigError("caller: a namespace, its ServiceAccount and an audience of the door's own")
    try:
        datetime.strptime(data["until"] if isinstance(data["until"], str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["until"]) else "", "%Y-%m-%d")
    except ValueError:
        raise DoorConfigError("until: the last day it answers, YYYY-MM-DD") from None
    files = data["workflows"]
    if not isinstance(files, dict) or not 0 < len(files) <= 5 or not all(_FILE_RE.fullmatch(name) and isinstance(inputs, list) and len(inputs) <= 12
                                                                         and all(isinstance(i, str) and _INPUT_RE.fullmatch(i) for i in inputs) for name, inputs in files.items()):
        raise DoorConfigError("workflows: {a file's name: [the inputs a start may give it]}")
    return DoorConfig(data["business"], repositories, {name: tuple(inputs) for name, inputs in files.items()}, listed("ghosts", _GHOST_RE, 10),
                      who["namespace"], who["service_account"], who["audience"], data["until"])


def address_ok(url) -> bool:
    """The door of the lab's own broker, and nothing else: the one address a sandbox's events entry may name as `forge_door`."""
    return url in (f"http://agent-broker.agent-broker.svc.cluster.local:{PORT}", f"http://agent-broker.agent-broker.svc:{PORT}")


def through(send):
    """The caller's side: `send` (forgetokens._http, forgereads.fetch), with a door that couldn't ask the forge read as a
    forge that was away, which it was."""
    def sent(*args, **kwargs):
        answer = send(*args, **kwargs)
        if answer[0] in (502, 503, 504):
            raise OSError("the door had no answer")
        return answer
    return sent


# ------------------------------------------------------------------ the list
#
# A field's check gives True for a value that may pass.

def _text(most: int):
    return lambda v: isinstance(v, str) and len(v) <= most and "\0" not in v


def _is(*values):
    return lambda v: any(v is w if isinstance(w, bool) else v == w and type(v) is type(w) for w in values)


def _like(pattern):
    return lambda v: isinstance(v, str) and pattern.fullmatch(v) is not None


def _list(check, most: int):
    return lambda v: isinstance(v, list) and len(v) <= most and all(check(item) for item in v)


def _label(v) -> bool:
    return (isinstance(v, int) and not isinstance(v, bool) and 0 < v < 10 ** 10) or (isinstance(v, str) and 0 < len(v) <= 100 and "\0" not in v)


def _inputs(names: tuple):
    return lambda v: isinstance(v, dict) and set(v) <= set(names) and all(_text(2000)(x) for x in v.values())


_BRANCH = _like(forgetokens._BRANCH_RE)
_P = forgereads._LIST
_NONE: dict = {}

# (method, what follows the repository, its parameters, its body's fields: (needed, others), where, what the log calls it).
# `where`: "both", "work" (the working copy alone) or "home" (the repository alone). A body of None: none may come.
_ROUTES = (
    ("GET", r"/git/commits/([0-9a-f]{40})", dict.fromkeys(("stat", "files", "verification"), re.compile("false")), None, "both", "commit"),
    ("GET", r"/commits/([0-9a-f]{40})/status", _P, None, "both", "checks"),
    ("GET", rf"/pulls/{_NUMBER}/reviews", _P, None, "both", "reviews"),
    ("GET", rf"/issues/{_NUMBER}/labels", _P, None, "both", "issue_labels"),
    ("GET", rf"/issues/comments/{_NUMBER}", _NONE, None, "both", "comment"),
    ("GET", rf"/issues/{_NUMBER}/comments", {**_P, "since": forgereads._TIME}, None, "both", "comments"),
    ("GET", rf"/issues/{_NUMBER}/timeline", _P, None, "both", "timeline"),
    ("GET", r"/issues", {**_P, "state": re.compile("open|closed|all"), "type": re.compile("issues|pulls"), "sort": re.compile("recentupdate"),
                         "labels": re.compile(r"[^\x00-\x1f\x7f]{1,500}"), "since": forgereads._TIME, "created_by": _LOGIN_RE}, None, "both", "issues"),
    ("GET", r"/actions/tasks", _P, None, "both", "tasks"),
    ("POST", r"/pulls", _NONE, ({"head": None, "base": _BRANCH, "title": _text(255), "body": _text(65000)}, {}), "both", "open_pull"),
    ("PATCH", rf"/pulls/{_NUMBER}", _NONE, ({"state": _is("closed", "open")}, {}), "both", "close_pull"),   # opened again: its checks once more
    ("POST", rf"/pulls/{_NUMBER}/reviews", _NONE, ({"event": _is("APPROVED"), "body": _text(20000), "commit_id": _like(_SHA_RE)}, {}), "both", "approve"),
    ("POST", rf"/pulls/{_NUMBER}/reviews/{_NUMBER}/dismissals", _NONE, ({"message": _text(500)}, {}), "both", "take_back"),
    ("POST", r"/issues", _NONE, ({"title": _text(255), "body": _text(65000)},
                                 {"labels": _list(_label, 30), "assignees": _list(_like(_LOGIN_RE), 10), "milestone": lambda v: isinstance(v, int) and _label(v)}), "home", "file_issue"),
    ("PATCH", rf"/issues/{_NUMBER}", _NONE, ({}, {"state": _is("open", "closed"), "body": _text(65000), "assignees": _list(_like(_LOGIN_RE), 10)}), "home", "edit_issue"),
    ("POST", rf"/issues/{_NUMBER}/comments", _NONE, ({"body": _text(65000)}, {}), "both", "write_comment"),
    ("PATCH", rf"/issues/comments/{_NUMBER}", _NONE, ({"body": _text(65000)}, {}), "both", "edit_comment"),
    ("POST", rf"/issues/{_NUMBER}/labels", _NONE, ({"labels": _list(_label, 30)}, {}), "both", "add_labels"),
    ("DELETE", rf"/issues/{_NUMBER}/labels/{_NUMBER}", _NONE, None, "both", "take_label"),
    # Which of its labels stay, by number: how one of two of the same name comes off.
    ("PUT", rf"/issues/{_NUMBER}/labels", _NONE, ({"labels": _list(lambda v: isinstance(v, int) and _label(v), 60)}, {}), "both", "take_label"),
    ("POST", r"/labels", _NONE, ({"name": _text(100), "color": _like(re.compile("#?[0-9a-fA-F]{6}"))}, {"description": _text(200)}), "home", "make_label"),
)
_ROUTES = tuple((method, re.compile(shape), *rest) for method, shape, *rest in _ROUTES)
_LABEL_PATH = re.compile(rf"/issues/{_NUMBER}/labels/([A-Za-z0-9_.~%-]{{1,300}})")
_BRANCH_PATH = re.compile(r"/branches/([A-Za-z0-9_.~%-]{1,600})")
_START_PATH = re.compile(r"/actions/workflows/([^/]{1,70})/dispatches")
_LABELS_PATH = re.compile(r"/orgs/([^/]{1,60})/labels")
_REPO_PATH = re.compile(r"/repos/([^/]{1,60})/([^/]{1,110})(|/.*)")


@dataclass(frozen=True)
class Asked:
    """A request on the list, as the door will send it."""
    what: str
    method: str
    path: str                 # after /api/v1, made here
    body: dict | None = None
    repository: str = ""


class Refused(Exception):
    """Not on the list; its text is a fixed word for the log."""


def _params(query: str, allowed: dict) -> str:
    """The parameters, each known, whole and once, put together again."""
    if not query:
        return ""
    try:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=12, errors="strict")
    except ValueError:
        raise Refused("bad_query") from None
    if len({name for name, _v in pairs}) != len(pairs) or any(name not in allowed or not allowed[name].fullmatch(value) for name, value in pairs):
        raise Refused("parameter_not_on_the_list")
    return "?" + urllib.parse.urlencode(pairs)


def _once(pairs: list) -> dict:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a name twice")
    return found


def _read(body: bytes) -> dict:
    try:
        found = json.loads(body.decode("utf-8"), object_pairs_hook=_once)
    except (ValueError, RecursionError):
        raise Refused("bad_body") from None
    if not isinstance(found, dict):
        raise Refused("bad_body")
    return found


def _fields(body: bytes, needed: dict, others: dict) -> dict:
    found = _read(body)
    if not set(needed) <= set(found) <= set(needed) | set(others) or not found:
        raise Refused("field_not_on_the_list")
    checks = {**needed, **others}
    if not all(checks[name] is None or checks[name](value) for name, value in found.items()):
        raise Refused("value_not_on_the_list")
    return found


class Rules:
    """The list, for one configuration."""

    def __init__(self, config: DoorConfig):
        self.config = config
        # As the forge writes each, by its name in small letters; and which are working copies.
        self.repositories, self.work, self.owners = {}, set(), {}
        for whole in config.repositories:
            copy = forgetokens.work_repository(whole)
            self.repositories[whole.lower()], self.repositories[copy.lower()] = whole, copy
            self.work.add(copy)
            self.owners[whole.split("/")[0].lower()] = whole.split("/")[0]

    def read(self, method: str, target: str, body: bytes, sudo: str) -> Asked:
        """The request as the door sends it; Refused when it isn't on the list."""
        path, mark, query = target.partition("?")
        if not path.startswith(_API + "/") or len(target) > 6000 or not target.isascii() or not target.isprintable() or "#" in target or (mark and not query):
            raise Refused("bad_path")
        path = path[len(_API):]
        if sudo and sudo not in self.config.ghosts:
            raise Refused("not_its_ghost")
        if body and method == "GET":
            raise Refused("bad_body")
        if path == "/user" and method == "GET" and not query:
            if not sudo:
                raise Refused("not_its_ghost")          # who a ghost is, never who the account is
            return Asked("who", method, path)
        if (found := _LABELS_PATH.fullmatch(path)) and method == "GET":
            owner = self.owners.get(found.group(1).lower())
            if owner is None:
                raise Refused("not_its_repository")
            return Asked("org_labels", method, f"/orgs/{owner}/labels{_params(query, _P)}")
        found = _REPO_PATH.fullmatch(path)
        if found is None:
            raise Refused("not_on_the_list")
        repository = self.repositories.get(f"{found.group(1)}/{found.group(2)}".lower())
        if repository is None:
            raise Refused("not_its_repository")
        return self.of_repository(method, repository, found.group(3), query, body, sudo)

    def of_repository(self, method: str, repository: str, rest: str, query: str, body: bytes, sudo: str) -> Asked:
        is_work = repository in self.work
        start = f"/repos/{repository}"
        if (found := _BRANCH_PATH.fullmatch(rest)) and method in ("GET", "DELETE"):
            branch = urllib.parse.unquote(found.group(1))
            if not _BRANCH(branch) or any(part in ("", ".", "..") for part in branch.split("/")):
                raise Refused("bad_branch")
            if query or body or (method == "DELETE" and not is_work):
                raise Refused("not_on_the_list")
            return Asked("branch" if method == "GET" else "drop_branch", method, f"{start}/branches/{urllib.parse.quote(branch, safe='')}", None, repository)
        if method == "DELETE" and (found := _LABEL_PATH.fullmatch(rest)) and not found.group(2).isdigit():
            # An organisation's label comes off by its name alone: Forgejo 15.0.13 answers 422 to its number.
            name = urllib.parse.unquote(found.group(2), errors="surrogateescape")
            if not 0 < len(name) <= 100 or not name.isprintable() or not name.isascii() or any(c in name for c in "/\\%?#") or name in (".", ".."):
                raise Refused("bad_label")
            if query or body:
                raise Refused("not_on_the_list")
            return Asked("take_label", method, f"{start}/issues/{found.group(1)}/labels/{urllib.parse.quote(name, safe='')}", None, repository)
        if (found := _START_PATH.fullmatch(rest)) and method == "POST":
            if is_work or found.group(1) not in self.config.workflows:
                raise Refused("not_its_workflow")
            sent = _fields(body, {"ref": _is("main", "refs/heads/main")}, {"inputs": _inputs(self.config.workflows[found.group(1)]), "return_run_info": _is(True)})
            if query or sudo:
                raise Refused("not_on_the_list")
            return Asked("start", method, f"{start}/actions/workflows/{found.group(1)}/dispatches", sent, repository)
        for on, shape, allowed, fields, where, what in _ROUTES:
            found = shape.fullmatch(rest) if on == method else None
            if found is None:
                continue
            if where != "both" and (where == "work") != is_work:
                raise Refused("not_there")
            asked = _params(query, allowed)
            sent = None
            if fields is not None:
                sent = _fields(body, *fields)
            elif body:
                raise Refused("bad_body")
            if what == "open_pull":
                self.head(sent["head"], repository)
            if what == "approve" and not sudo:
                raise Refused("not_its_ghost")          # an approval is a ghost's, never the account's
            return Asked(what, method, start + rest + asked, sent, repository)
        if method == "GET":
            # The tick's own list of reads (forgereads.py), which knows no owner but these two and no `..`.
            try:
                pairs = dict(urllib.parse.parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=12, errors="strict")) if query else {}
            except ValueError:
                raise Refused("bad_query") from None
            if query.count("&") + 1 != len(pairs) and query:
                raise Refused("parameter_not_on_the_list")
            read = forgereads.parse({"schema": 1, "path": f"repos/{repository}{rest}", "params": pairs}, repository.split("/")[0].removesuffix(forgewake.WORK_SUFFIX))
            if read is not None:
                return Asked(read.kind, method, f"/{read.target}", None, repository)
        raise Refused("not_on_the_list")

    def head(self, head, repository: str) -> None:
        """A pull request's own branch, or one of the working copy into its repository. Never another fork's."""
        owner, colon, branch = head.rpartition(":") if isinstance(head, str) else ("", "", None)
        copy = f"{repository.split('/')[0]}{forgewake.WORK_SUFFIX}"
        if not _BRANCH(branch) or (colon and (repository in self.work or owner.lower() != copy.lower())):
            raise Refused("not_its_branch")


class Door:
    """The port's app: who asks, the list, and the forge asked with the account."""

    def __init__(self, config: DoorConfig, url: str, forge_dir: str, reviewer, log, clock=time.time, http=forgetokens._http, fetch=forgereads.fetch):
        self.config, self.url, self.forge_dir, self.reviewer, self.log_line, self.clock = config, url, forge_dir, reviewer, log, clock
        self.http, self.fetch, self.rules = http, fetch, Rules(config)
        self.site = _Site(config.audience, config.namespace, config.service_account)

    def log(self, **fields) -> None:
        self.log_line(**fields)

    def body_limit(self, _method: str, _target: str) -> int:
        return MAX_BODY

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if self.clock() >= self.config.ends_at:
            return self.refuse(410, "ended", method, target, remote)
        token = self.token(headers.get("authorization"))
        if token is None:
            return self.refuse(401, "no_token", method, target, remote)
        who, why = self.reviewer.review(token, self.site)
        if who is None:
            return self.refuse(503 if why == "unavailable" else 401, why, method, target, remote)
        sudo = headers.get("sudo", "")
        try:
            asked = self.rules.read(method, target, body, sudo)
        except Refused as error:
            return self.refuse(403, str(error), method, target, remote, pod=who["pod_name"], sudo=sudo)
        status, total, raw = self.ask(asked.method, asked.path, asked.body, sudo)
        if asked.method != "GET" or status in (502, 503):
            self.log(event="forge_door", decision="answered", what=asked.what, status=status, repository=asked.repository, user=sudo or ENGINE,
                     pod=who["pod_name"], remote=remote)
        extra = {"X-Total-Count": total} if re.fullmatch(r"[0-9]{1,12}", total) else {}
        if status == 204:
            return status, None, extra
        return status, raw or b"{}", extra

    def unread(self, status: int, why: str, remote: str) -> None:
        """A request the port turned away before it was one (too large, cut short, no HTTP)."""
        self.log(event="forge_door", decision="refused", reason=str(why)[:60], status=status, remote=remote)

    def refuse(self, status: int, why: str, method: str, target: str, remote: str, pod: str = "", sudo: str = "") -> tuple:
        path = str(target).split("?", 1)[0][:200]
        self.log(event="forge_door", decision="refused", reason=why, method=str(method)[:8], path=path if re.fullmatch(r"[A-Za-z0-9/_.%~:-]*", path) else "unprintable",
                 sudo=sudo if _LOGIN_RE.fullmatch(sudo) else "", pod=pod, remote=remote)
        return status, {"error": "refused", "reason": why}

    @staticmethod
    def token(authorization: str | None) -> str | None:
        kind, _, value = (authorization or "").partition(" ")
        if kind.lower() != "basic":
            return None
        try:
            user, colon, token = base64.b64decode(value.strip(), validate=True).decode("ascii").partition(":")
        except (ValueError, binascii.Error):
            return None
        return token if colon and user == ENGINE and token else None

    def ask(self, method: str, path: str, body: dict | None = None, sudo: str = "") -> tuple:
        """(status, how many there are, the answer) of the forge; 503 without the account, 502 when it was away or sent elsewhere."""
        found = forgewake.account(self.forge_dir, self.config.business)
        if found is None or found[0] != ENGINE:
            return 503, "", b""
        headers = {"Authorization": "Basic " + base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode(), "Accept": "application/json", "User-Agent": "agent-broker",
                   **({"Sudo": sudo} if sudo else {})}
        try:
            if method == "GET":
                status, total, raw = self.fetch(f"{self.url}{_API}{path}", headers)
            else:
                data = b"" if body is None else json.dumps(body, separators=(",", ":")).encode()
                if body is not None:
                    headers["Content-Type"] = "application/json"
                (status, raw), total = self.http(method, f"{self.url}{_API}{path}", headers, data if method != "DELETE" else None, FORGE_SECONDS), ""
        except OSError:
            return 502, "", b""
        # The forge refusing the account itself is no answer to the caller's request; and nobody is sent on.
        return (502, "", b"") if status == 401 or not 200 <= status < 600 or 300 <= status < 400 else (status, total, raw)


@dataclass(frozen=True)
class _Site:
    """What deskservice.TokenReviewer holds a token to."""
    audience: str
    namespace: str
    service_account: str
