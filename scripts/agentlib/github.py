"""The one place this repo talks to GitHub.

Every script goes through `GitHub`, so the tests can swap in a fake with the
same methods. Standard library only (urllib). The token is never printed:
errors carry the method, the path and GitHub's message, nothing else.
"""

from __future__ import annotations

import base64
import io
import json
import re
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import weakref
from datetime import datetime, timedelta, timezone

__all__ = ["GitHub", "GitHubError", "RateLimited", "ACTIONS_BOT", "limit_wait"]

# The author of everything a workflow writes with its own GITHUB_TOKEN.
ACTIONS_BOT = "github-actions[bot]"

_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')
_COMMIT = re.compile(r"[0-9a-f]{7,40}")


def endpoint(path: str) -> str:
    """What a request asked for, with nothing of whose: `repos/acme/app/
    issues/7/events` is `issues/N/events`, a commit `S`, a branch or a
    file's path after `contents/`, `git/ref/` or `branches/` is `X`. For
    counting the calls by kind; never a decision."""
    parts = [p for p in urllib.parse.unquote(path).split("/") if p]
    if parts[:1] == ["repos"] and len(parts) >= 3:
        parts = parts[3:] or ["repo"]
    elif parts[:1] in (["orgs"], ["users"]) and len(parts) >= 2:
        parts = [parts[0], "O", *parts[2:]]
    out = []
    for part in parts:
        if out and out[-1] in ("contents", "ref", "refs", "branches", "trees", "blobs", "compare"):
            out.append("X")
            break
        out.append("X" if out and out[-1] == "workflows" else "N" if part.isdigit() else "S" if _COMMIT.fullmatch(part) else part)
    return "/".join(out)[:60] or "-"
_RETRY_STATUS = (500, 502, 503, 504)


# Repositories to one query of `closed_issues_many`, and issues or pull
# requests to one of `comments_many`.
CLOSED_BATCH = 10
COMMENTS_BATCH = 40

_CLOSED_ISSUES = (
    "issues(states:CLOSED,first:100,filterBy:{since:$since},orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number title closedAt stateReason "
    "labels(first:30){nodes{name}} timelineItems(itemTypes:[CLOSED_EVENT],last:1){nodes{... on ClosedEvent{actor{login} closer{__typename "
    "... on PullRequest{number author{login} headRefName repository{name}} ... on Commit{oid}}}}}}}"
)
_COMMENTS = "comments(first:100){totalCount pageInfo{hasNextPage} nodes{databaseId body createdAt updatedAt url author{__typename login}}}"

# Issues and branches to one query of `issue_reads`.
ISSUE_BATCH = 40
_ACTOR = "actor{__typename login}"
_TIMELINE = ("timelineItems(itemTypes:[LABELED_EVENT,UNLABELED_EVENT,RENAMED_TITLE_EVENT],first:100){pageInfo{hasNextPage} nodes{__typename "
             f"... on LabeledEvent{{createdAt {_ACTOR} label{{name}}}} ... on UnlabeledEvent{{createdAt {_ACTOR} label{{name}}}} "
             f"... on RenamedTitleEvent{{createdAt {_ACTOR} previousTitle currentTitle}}}}}}")
_BRANCH_PULLS = ("states:[OPEN,CLOSED,MERGED],first:100,orderBy:{field:CREATED_AT,direction:DESC}){pageInfo{hasNextPage} "
                 "nodes{number state createdAt closedAt mergedAt headRefName headRefOid headRepositoryOwner{login} headRepository{nameWithOwner} "
                 "author{__typename login}}}")
_EVENT_KINDS = {"LabeledEvent": "labeled", "UnlabeledEvent": "unlabeled", "RenamedTitleEvent": "renamed"}


def rest_login(actor) -> str:
    """A GraphQL actor's login as REST says it: an app's ends in `[bot]`
    (GraphQL leaves that off); none is ''."""
    if not isinstance(actor, dict) or not actor.get("login"):
        return ""
    login = str(actor["login"])
    return f"{login}[bot]" if actor.get("__typename") == "Bot" and not login.endswith("[bot]") else login


def _closed_issues(repository: dict, repo: str) -> list[dict]:
    out = []
    for node in repository["issues"]["nodes"]:
        event = next(iter(node["timelineItems"]["nodes"]), None) or {}
        closer = event.get("closer") or None
        if closer and closer.get("__typename") == "PullRequest":
            closer = {"kind": "pull", "repo": (closer.get("repository") or {}).get("name") or repo, "number": int(closer["number"]),
                      "author": (closer.get("author") or {}).get("login") or "", "branch": closer.get("headRefName") or ""}
        elif closer and closer.get("__typename") == "Commit":
            closer = {"kind": "commit"}
        else:
            closer = None
        out.append({"number": int(node["number"]), "title": node.get("title") or "", "labels": [l["name"] for l in node["labels"]["nodes"]],
                    "closed_at": node.get("closedAt"), "reason": str(node.get("stateReason") or "completed").lower(),
                    "by": (event.get("actor") or {}).get("login") or "", "closer": closer})
    return out


def _comments(connection: dict) -> list[dict] | None:
    """REST-shaped comments from a GraphQL connection, or None when it does
    not hold all of them."""
    nodes = connection["nodes"]
    if connection["pageInfo"]["hasNextPage"] or connection["totalCount"] != len(nodes):
        return None
    return [{"id": int(node["databaseId"]), "user": {"login": rest_login(node.get("author"))} if node.get("author") else None,
             "body": node.get("body") or "", "created_at": node["createdAt"], "updated_at": node["updatedAt"], "html_url": node.get("url")}
            for node in nodes]



def issue_reads_query(numbers: list, branches: list) -> str:
    """The query `issue_reads` asks: `e<n>` for each item's events, `b<i>`
    (with variable $b<i>) for each branch's pull requests."""
    heads = "".join(f",$b{i}:String!" for i in range(len(branches)))
    fields = "".join(f"e{int(n)}:issueOrPullRequest(number:{int(n)}){{... on Issue{{{_TIMELINE}}} ... on PullRequest{{{_TIMELINE}}}}} " for n in numbers)
    fields += "".join(f"b{i}:pullRequests(headRefName:$b{i},{_BRANCH_PULLS} " for i in range(len(branches)))
    return f"query($owner:String!,$name:String!{heads}){{repository(owner:$owner,name:$name){{{fields}}}}}"


def parse_issue_reads(data, owner: str, numbers: list, branches: list) -> dict:
    """GitHub's answer to `issue_reads_query`, shaped as the REST reads give
    the fields the planner reads: {"events": {number: [{event, actor:
    {login}, created_at, label: {name}} | {event: renamed, actor,
    created_at, rename: {from, to}}]}, "pulls": {branch: [{number, state,
    created_at, closed_at, merged_at, user: {login}, head: {ref, sha, repo:
    {full_name}}}]}}, in GitHub's order
    (events oldest first; pull requests newest first, from branches of
    `owner` only, as REST's `head=<owner>:<branch>`). An item or branch whose
    answer is missing, in error or not whole is left out: the caller asks
    REST for it."""
    out = {"events": {}, "pulls": {}}
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        return out
    errors = [tuple(error.get("path") or ()) for error in data.get("errors") or [] if isinstance(error, dict)]
    if any(len(path) < 2 for path in errors):
        return out
    broken = {path[1] for path in errors}
    repository = data["data"].get("repository")
    if not isinstance(repository, dict):
        return out
    for number in numbers:
        alias = f"e{int(number)}"
        try:
            timeline = repository[alias]["timelineItems"]
            if alias in broken or timeline["pageInfo"]["hasNextPage"]:
                continue
            events = []
            for node in timeline["nodes"]:
                kind = _EVENT_KINDS.get((node or {}).get("__typename"))
                if kind is None:
                    raise ValueError("an event of another kind")
                actor = node.get("actor")
                if not rest_login(actor):
                    # GraphQL can answer an event without its actor (seen for
                    # the app's own labels, read with its installation
                    # token: the related change, #996-#998 on 2 Dec 2026, "applied by
                    # an unknown account" tick after tick). Who labelled is
                    # what the start check reads, so the item goes to REST,
                    # which always names the actor.
                    raise ValueError("an event without its actor")
                event = {"event": kind, "actor": {"login": rest_login(actor)}, "created_at": node["createdAt"]}
                if kind == "renamed":
                    event["rename"] = {"from": node.get("previousTitle"), "to": node.get("currentTitle")}
                else:
                    event["label"] = {"name": node["label"]["name"]}
                events.append(event)
        except (KeyError, TypeError, ValueError):
            continue
        out["events"][int(number)] = events
    for i, branch in enumerate(branches):
        alias = f"b{i}"
        try:
            found = repository[alias]
            if alias in broken or found["pageInfo"]["hasNextPage"]:
                continue
            pulls = []
            for node in found["nodes"]:
                if node["headRefName"] != branch or str((node.get("headRepositoryOwner") or {}).get("login") or "").lower() != owner.lower():
                    continue
                head_repo = (node.get("headRepository") or {}).get("nameWithOwner")
                pulls.append({"number": int(node["number"]), "state": "open" if node["state"] == "OPEN" else "closed", "created_at": node.get("createdAt"),
                              "closed_at": node.get("closedAt"), "merged_at": node.get("mergedAt"),
                              "user": {"login": rest_login(node.get("author"))} if node.get("author") else None,
                              "head": {"ref": node["headRefName"], "sha": node.get("headRefOid"), "repo": {"full_name": head_repo} if head_repo else None}})
        except (KeyError, TypeError, ValueError):
            continue
        out["pulls"][branch] = pulls
    return out


# The control repository's completed workflow runs the session store keeps
# (the related change follow-up; migration 077), by (repository in lower case, run id),
# for this process: `workflow_run` answers from here first. Seeded from the
# ledgers' file the tick's fetch step or a run's `ledgers` job left
# (agentlib/ledgerread.py `use_runs`); empty: every run is GitHub's, as before.
# KEPT_COUNTS: how many were answered from here and how many asked of GitHub.
KEPT_RUNS: dict = {}
# A kept run younger than this is asked of GitHub all the same: it may be
# re-run (a new attempt, a new conclusion) after the store kept it. Measured
# on the control repository, 2026-11-26 to 12-03: of 6,604 runs, 35 were
# re-run, every one by hand, the longest 34 minutes after its first attempt
# ended (half within 5 minutes, 99% within 34); the doctor re-ran none. So
# two hours covers every re-run seen, with room. The store keeps each attempt
# and readers take the newest; a run re-run later is kept again at the copy's
# next pass, and until then reads as its last kept attempt, which can only
# keep a later line from counting, never make one count.
KEPT_SETTLED_HOURS = 2
# And the jobs of the kept work and review runs, by the same key (the doctor's arch check).
KEPT_JOBS: dict = {}
# `listed`: run checks answered by the tick's own list of its newest runs
# (agentlib/planner.py `load_runs`, one call for 100), asked of neither.
KEPT_COUNTS: dict = {"kept": 0, "asked": 0, "young": 0, "listed": 0}


def _settled(record: dict) -> bool:
    """A kept run old enough to answer from the store (KEPT_SETTLED_HOURS)."""
    try:
        created = datetime.strptime(str(record.get("created_at") or ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return datetime.now(timezone.utc) - created >= timedelta(hours=KEPT_SETTLED_HOURS)


class GitHubError(Exception):
    def __init__(self, status: int, method: str, path: str, message: str):
        self.status = status
        self.method = method
        self.path = path
        self.message = message
        super().__init__(f"GitHub {method} {path}: {status} {message}")


# Every GitHub client made in this process (weakly held): runtime prints what
# they spent when the process ends, so each job's share of a budget is seen.
CLIENTS: "weakref.WeakSet" = weakref.WeakSet()
# What the clients already let go of had spent, each when it went (`__del__`):
# the weak set alone lost every client a function made and dropped before the
# end, so on 3 Dec 2026 only a step that failed on the rate limit (its client
# kept alive by the error) printed its line, and the workflow token's
# spenders could not be told.
SPENT: list = []


class RateLimited(GitHubError):
    """GitHub refused for the token's rate limit (`limit_wait`), and waiting
    for it would take longer than this client may wait (`GitHub.limit_wait`).
    `reset`: when GitHub said it may be asked again (a Unix time). A
    GitHubError, so every caller that handles one handles this the same
    way; the ones that must stop between whole steps look for it."""

    def __init__(self, status: int, method: str, path: str, message: str, reset: float):
        super().__init__(status, method, path, message)
        self.reset = reset


# How many times one request waits for the limit before it gives up anyway.
MOST_LIMIT_WAITS = 4
# How long after a client is made its App installation token is still good
# for a wait to end in (GitHub's tokens last 60 minutes).
TOKEN_MINUTES = 55


def waited_words(seconds: float) -> str:
    if seconds <= 0:
        return ""
    minutes = max(1, round(seconds / 60))
    return f"waited {minutes} minute{'s' if minutes != 1 else ''} for GitHub's allowance"


def limit_wait(status: int, headers, now: float) -> float | None:
    """How long GitHub said to wait before asking again, when `status` and
    `headers` are a refusal for the rate limit; None for any other answer.

    The primary limit: 403 or 429 with `x-ratelimit-remaining: 0` and
    `x-ratelimit-reset` (a Unix time): until a second after the reset. A
    secondary limit: 403 or 429 with `retry-after` (seconds). (GitHub's REST
    documentation, "Rate limits for the REST API": exceeding either.)"""
    if status not in (403, 429) or headers is None:
        return None
    try:
        after = str(headers.get("retry-after") or "").strip()
        remaining = str(headers.get("x-ratelimit-remaining") or "").strip()
        reset = str(headers.get("x-ratelimit-reset") or "").strip()
    except AttributeError:
        return None
    if after.isdigit():
        return max(1.0, float(after))
    if remaining == "0" and reset.isdigit():
        return max(1.0, int(reset) - now + 1)
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _Kept(io.BytesIO):
    """An answer read whole: a kept one GitHub said had not changed, or a
    fresh one just kept. Read as a response is (`read`, `headers`)."""

    status = 200

    def __init__(self, body: bytes, link: str):
        super().__init__(body)
        self.headers = {"Link": link} if link else {}

    def __exit__(self, *exc):
        return False


class GitHub:
    # The longest a client made in this process waits in all for GitHub's
    # rate limit, in seconds, unless it is made with its own: each script
    # sets it for what it does (scripts/plan.py and act.py a few seconds, a
    # work run's start a few minutes, its publish and record up to 70
    # minutes; docs/how-it-works.md, "GitHub's rate limit"). 0: never wait.
    default_limit_wait = 0.0

    def __init__(self, token: str, api: str = "https://api.github.com", timeout: int = 30, limit_wait: float | None = None,
                 sleep=time.sleep, clock=time.time):
        if not token:
            raise ValueError("no GitHub token")
        self._token = token
        self.api = api.rstrip("/")
        self.timeout = timeout
        self.limit_wait = float(GitHub.default_limit_wait if limit_wait is None else limit_wait)
        self._sleep, self._clock = sleep, clock
        # Seconds waited for the rate limit so far (the run record says them),
        # and the refusal that ran past `limit_wait`: until its reset, every
        # request is refused at once with it, unsent, so a step that has
        # run out stops quickly instead of asking again and again.
        self.limit_waited = 0.0
        self.exhausted: RateLimited | None = None
        # An App's installation token (`ghs_`) lives an hour from when it was
        # minted, which was just before this client was made: no wait may
        # run past 55 minutes from now, or what follows it would be refused
        # for the token instead.
        self._token_until = self._clock() + TOKEN_MINUTES * 60 if token.startswith("ghs_") else None
        # Every request sent, retries included; of them the GraphQL ones
        # (the rest are REST), and the seconds spent waiting for GitHub's
        # answers (to its headers, and the pauses between retries). Counted
        # for the plan's cost line (agentlib/plancost.py); nothing decides
        # by them.
        self.calls = 0
        self.graphql_calls = 0
        self.wait_seconds = 0.0
        # The token's rate-limit allowance as GitHub's latest answer gave it,
        # by resource (`core`, `graphql`, ...): {remaining, limit, reset (a
        # Unix time)}. From the `x-ratelimit-*` headers every answer carries,
        # so knowing it costs no call (`rate_allowance`). For the plan's cost
        # line; nothing decides by it.
        self.rate: dict[str, dict] = {}
        # Requests sent by what they asked for (`endpoint`: the path with
        # its owner, repository, numbers and commits taken out), for the
        # same line: which reads the calls went to.
        self.endpoint_calls: dict[str, int] = {}
        # The answers kept from the tick before (agentlib/kept.py `Kept`):
        # a read it keeps is sent with the ETag of its last answer, and a
        # `304 Not Modified` (which GitHub does not count against the rate
        # limit) is answered with that answer. None: every read is a full one.
        self.kept = None
        # Requests GitHub answered 304, for the cost line.
        self.not_modified = 0
        self._refreshed_runs: dict = {}
        # Every client this process made, for the job's own cost line at its
        # end (agentlib/runtime.py `report_github_calls`).
        CLIENTS.add(self)

    # ----------------------------------------------------------- transport

    def _open(self, method, url, body=None, accept=None, follow=True):
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": accept or "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "agents-control",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        plain_get = method == "GET" and accept is None and follow and self.kept is not None
        if plain_get:
            # A finished run of this repository the tick before kept: used
            # without asking (agentlib/kept.py `without_asking`); no request.
            found = self.kept.without_asking(url, self._clock())
            if found is not None:
                return _Kept(*found)
        listing = plain_get and self.kept.is_runs_list(url)
        kept = self.kept if plain_get and self.kept.kind(url) else None
        etag = kept.etag(url) if kept else None
        if etag:
            headers["If-None-Match"] = etag
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
        path = urllib.parse.urlsplit(url).path
        graphql = path.rstrip("/").endswith("/graphql")
        started = time.monotonic()
        try:
            response = self._attempts(opener, request, method, path, graphql, follow, url if etag else None)
            if listing and not isinstance(response, _Kept):
                # The runs listing: a kept run it shows changed is dropped.
                with response:
                    raw, link = response.read(), response.headers.get("Link") or ""
                self.kept.observe_runs(raw)
                return _Kept(raw, link)
            if kept is None or isinstance(response, _Kept):
                return response
            with response:
                raw = response.read()
                link, tag = response.headers.get("Link") or "", response.headers.get("ETag")
            kept.answered(url, tag, raw, link)
            return _Kept(raw, link)
        finally:
            self.wait_seconds += time.monotonic() - started

    def _graphql(self, name: str, body: dict):
        """One GraphQL query, counted under the method that asked it
        (`graphql:<name>` in `endpoint_calls`), so a step's GitHub calls line
        and the Plan cost ledger say which query spent them."""
        self._graphql_name = name
        try:
            return self.request("POST", "graphql", body=body)
        finally:
            self._graphql_name = ""

    def _attempts(self, opener, request, method, path, graphql, follow, conditional=None):
        last = None
        named = getattr(self, "_graphql_name", "")
        kind = (f"graphql:{named}" if named else "graphql") if graphql else endpoint(path)
        if self.exhausted is not None:
            if self._clock() < self.exhausted.reset:
                raise self.exhausted
            self.exhausted = None
        attempt = waits = 0
        while attempt < 4:
            self.calls += 1
            self.endpoint_calls[kind] = self.endpoint_calls.get(kind, 0) + 1
            if graphql:
                self.graphql_calls += 1
            try:
                response = opener.open(request, timeout=self.timeout)
                self._note_rate(getattr(response, "headers", None), graphql)
                return response
            except urllib.error.HTTPError as error:
                self._note_rate(error.headers, graphql)
                if error.code == 304 and conditional:
                    # Not modified: the kept answer, byte for byte.
                    error.close()
                    self.not_modified += 1
                    return _Kept(*self.kept.unchanged(conditional))
                if not follow and error.code in (301, 302, 303, 307, 308):
                    return error
                detail = ""
                try:
                    payload = json.loads(error.read().decode("utf-8", "replace"))
                    detail = str(payload.get("message", ""))
                    for item in payload.get("errors") or []:
                        if isinstance(item, dict) and item.get("message"):
                            detail += f"; {item['message']}"
                        elif isinstance(item, dict) and item.get("code"):
                            detail += f"; {item.get('field', '')} {item['code']}"
                except (ValueError, AttributeError):
                    pass
                finally:
                    error.close()
                last = GitHubError(error.code, method, path, detail[:300] or error.reason)
                wait = limit_wait(error.code, error.headers, self._clock())
                if wait is not None:
                    # Refused for the rate limit: nothing was done, so asking
                    # again is safe for a write too. Within this client's
                    # wait, after the time GitHub named; past it, stop.
                    if (waits < MOST_LIMIT_WAITS and self.limit_waited + wait <= self.limit_wait
                            and (self._token_until is None or self._clock() + wait < self._token_until)):
                        waits += 1
                        self.limit_waited += wait
                        print(f"GitHub's rate limit: waiting {wait / 60:.1f} min for its allowance ({method} {endpoint(path)}).", flush=True)
                        self._sleep(wait)
                        continue
                    self.exhausted = RateLimited(error.code, method, path, last.message, self._clock() + wait)
                    raise self.exhausted from None
                if error.code not in _RETRY_STATUS or method not in ("GET", "HEAD"):
                    raise last from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
                last = GitHubError(0, method, path, f"network error: {type(error).__name__}")
                if method not in ("GET", "HEAD"):
                    raise last from None
            time.sleep(1 + attempt * 2)
            attempt += 1
        raise last

    def __del__(self):
        # What it spent, for the job's line at the end (`SPENT`); never an error.
        try:
            if getattr(self, "calls", 0):
                SPENT.append(types.SimpleNamespace(calls=self.calls, not_modified=self.not_modified, rate=dict(self.rate),
                                                   endpoint_calls=dict(self.endpoint_calls)))
        except Exception:  # noqa: BLE001 - a measurement
            pass

    def waited_words(self) -> str:
        """`waited N minutes for GitHub's allowance`, or '' when it never waited."""
        return waited_words(self.limit_waited)

    def _note_rate(self, headers, graphql: bool) -> None:
        """Keep the allowance an answer's `x-ratelimit-*` headers state."""
        try:
            remaining, limit, reset = (headers.get(f"x-ratelimit-{name}") for name in ("remaining", "limit", "reset"))
            resource = str(headers.get("x-ratelimit-resource") or ("graphql" if graphql else "core"))
        except AttributeError:
            return
        try:
            self.rate[resource[:40]] = {"remaining": int(remaining), "limit": int(limit), "reset": int(reset)}
        except (TypeError, ValueError):
            return

    def rate_allowance(self, ask: bool = True) -> dict:
        """The token's remaining allowance by resource, {core: {remaining,
        limit, reset}, graphql: {...}}: from the headers of the answers
        already read (no call), or, when there were none and `ask`, from
        `GET /rate_limit` (which GitHub does not count against the limit).
        Empty when neither says."""
        if not self.rate and ask:
            try:
                data = self.get("rate_limit")
            except GitHubError:
                return {}
            for name, row in ((data or {}).get("resources") or {}).items():
                if name in ("core", "graphql") and isinstance(row, dict):
                    try:
                        self.rate[name] = {"remaining": int(row["remaining"]), "limit": int(row["limit"]), "reset": int(row["reset"])}
                    except (KeyError, TypeError, ValueError):
                        continue
        return {name: dict(row) for name, row in self.rate.items()}

    def _url(self, path: str, params: dict | None = None) -> str:
        url = path if path.startswith("https://") else f"{self.api}/{path.lstrip('/')}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
        return url

    def request(self, method: str, path: str, params: dict | None = None, body=None):
        with self._open(method, self._url(path, params), body=body) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def get(self, path: str, **params):
        return self.request("GET", path, params)

    def paginate(self, path: str, params: dict | None = None, key: str | None = None, max_pages: int = 50) -> list:
        """Follow `Link: rel=next` to the end. `key` unwraps `{key: [...]}` pages."""
        out: list = []
        params = dict(params or {})
        params.setdefault("per_page", 100)
        url = self._url(path, params)
        for page_number in range(max_pages):
            with self._open("GET", url) as response:
                page = json.loads(response.read() or b"null")
                link = response.headers.get("Link", "")
            if key and isinstance(page, dict):
                page = page.get(key, [])
            out.extend(page or [])
            match = _NEXT.search(link or "")
            if not match:
                return out
            url = match.group(1)
            if not url.startswith(self.api + "/"):
                raise GitHubError(0, "GET", path, "pagination left the API host")
        if max_pages < 50:
            return out  # the caller asked for the first pages only
        raise GitHubError(0, "GET", path, f"more than {max_pages} pages")

    def text(self, path: str, accept: str, max_bytes: int, params: dict | None = None) -> tuple[str, bool]:
        """A text body (a diff, a log). Returns (text, truncated)."""
        with self._open("GET", self._url(path, params), accept=accept) as response:
            raw = response.read(max_bytes + 1)
        return raw[:max_bytes].decode("utf-8", "replace"), len(raw) > max_bytes

    # ------------------------------------------------------------ reads

    def org_repos(self, org: str) -> list[dict]:
        """Every repository the token can see in the org.

        An App installation token (`ghs_...`) asks for the installation's own
        list, which is exactly what it can reach; any other token (a person's,
        in a dry run) lists the organisation.
        """
        if self._token.startswith("ghs_"):
            try:
                repos = self.paginate("installation/repositories", key="repositories")
                return [r for r in repos if (r.get("owner") or {}).get("login", "").lower() == org.lower()]
            except GitHubError as error:
                if error.status not in (401, 403, 404):
                    raise
        return self.paginate(f"orgs/{org}/repos", {"type": "all"})

    def repo(self, owner: str, repo: str) -> dict:
        return self.get(f"repos/{owner}/{repo}")

    def open_items(self, owner: str, repo: str) -> list[dict]:
        """Open issues AND pull requests, issue-shaped (PRs carry `pull_request`)."""
        try:
            return self.paginate(f"repos/{owner}/{repo}/issues", {"state": "open"})
        except GitHubError as error:
            if error.status not in (404, 410):
                raise
        # Issues are turned off: only pull requests can exist.
        pulls = self.paginate(f"repos/{owner}/{repo}/pulls", {"state": "open"})
        return [dict(p, pull_request={"url": p.get("url")}) for p in pulls]

    def closed_items(self, owner: str, repo: str, since: str) -> list[dict]:
        """Issues and pull requests closed and updated since `since` (at most 300)."""
        return self.paginate(f"repos/{owner}/{repo}/issues", {"state": "closed", "since": since, "sort": "updated", "direction": "desc"}, max_pages=3)

    def closed_pulls(self, owner: str, repo: str) -> list[dict]:
        """The 100 most recently updated closed pull requests, newest first
        (one page on purpose). Pull-request shaped: they carry `head`, `base`
        and `merged_at`."""
        return self.paginate(f"repos/{owner}/{repo}/pulls", {"state": "closed", "sort": "updated", "direction": "desc"}, max_pages=1)

    def pull_files(self, owner: str, repo: str, number: int, max_pages: int = 40) -> list[dict]:
        """Every changed file of a pull request (GitHub lists at most 3000)."""
        return self.paginate(f"repos/{owner}/{repo}/pulls/{int(number)}/files", max_pages=max_pages)

    def pull_commits(self, owner: str, repo: str, number: int, max_pages: int = 3) -> list[dict]:
        """A pull request's commits, oldest first (GitHub lists at most 250)."""
        return self.paginate(f"repos/{owner}/{repo}/pulls/{int(number)}/commits", max_pages=max_pages)

    def branch_runs(self, owner: str, repo: str, branch: str) -> list[dict]:
        """The latest 30 workflow runs on a branch, newest first."""
        page = self.get(f"repos/{owner}/{repo}/actions/runs", branch=branch, per_page=30)
        return (page or {}).get("workflow_runs", [])

    def workflow_run(self, owner: str, repo: str, run_id: int) -> dict | None:
        """One workflow run, or None if there is no such run. A completed run
        the session store keeps (KEPT_RUNS, seeded from the ledgers' file:
        agentlib/ledgerread.py `use_runs`) is answered from there, without a
        call, once it is KEPT_SETTLED_HOURS old (a completed attempt never
        changes, a younger run may be re-run). KEPT_COUNTS also counts the
        runs asked that were younger than that (`young`): what the settle
        window costs."""
        kept = KEPT_RUNS.get((str(repo).lower(), int(run_id)))
        if kept is not None and _settled(kept):
            KEPT_COUNTS["kept"] += 1
            return dict(kept)
        KEPT_COUNTS["asked"] += 1
        try:
            found = self.get(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}")
            if isinstance(found, dict) and not _settled(found):
                KEPT_COUNTS["young"] += 1
            return found
        except GitHubError as error:
            if error.status == 404:
                return None
            raise

    def refresh_workflow_run(self, owner: str, repo: str, run_id: int) -> dict | None:
        key = (owner.lower(), repo.lower(), int(run_id))
        if key not in self._refreshed_runs:
            self._refreshed_runs[key] = None
            KEPT_COUNTS["asked"] += 1
            try:
                url = self._url(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}")
                # Explicit Accept bypasses the persisted HTTP answer as well as KEPT_RUNS.
                with self._open("GET", url, accept="application/vnd.github+json") as response:
                    found = json.loads(response.read())
                self._refreshed_runs[key] = found if isinstance(found, dict) and found.get("id") == int(run_id) else None
            except GitHubError as error:
                self._refreshed_runs[key] = None if error.status == 404 else error
        found = self._refreshed_runs[key]
        if isinstance(found, GitHubError):
            raise found
        return dict(found) if found is not None else None

    def issue_edits(self, owner: str, repo: str, number: int) -> list[dict]:
        """The edit history of an issue's body: [{at, editor, deleted_at}].
        Raises when the history cannot be read; callers must refuse then."""
        query = (
            "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){issue(number:$number){"
            "userContentEdits(first:100){totalCount nodes{editedAt deletedAt editor{login}}}}}}"
        )
        data = self._graphql("issue_edits", {"query": query, "variables": {"owner": owner, "name": repo, "number": int(number)}})
        if not isinstance(data, dict) or data.get("errors"):
            raise GitHubError(0, "POST", "graphql", "the edit history could not be read")
        try:
            edits = data["data"]["repository"]["issue"]["userContentEdits"]
            nodes = edits["nodes"]
            if edits["totalCount"] > len(nodes):
                raise GitHubError(0, "POST", "graphql", "the edit history is longer than could be read")
            return [{"at": n["editedAt"], "deleted_at": n.get("deletedAt"), "editor": (n.get("editor") or {}).get("login") or ""} for n in nodes]
        except (KeyError, TypeError) as error:
            raise GitHubError(0, "POST", "graphql", "the edit history could not be read") from error

    def closed_issues(self, owner: str, repo: str, since: str) -> list[dict]:
        """Issues closed and updated since `since`, newest change first, at
        most 100: [{number, title, labels, closed_at, reason (completed,
        not_planned or duplicate), by (who closed it), closer ({kind: pull,
        repo, number, author, branch} | {kind: commit} | None)}]. One query
        per repository: what closed each, as GitHub's own closed event says."""
        query = "query($owner:String!,$name:String!,$since:DateTime!){repository(owner:$owner,name:$name){" + _CLOSED_ISSUES + "}}"
        data = self._graphql("closed_issues", {"query": query, "variables": {"owner": owner, "name": repo, "since": since}})
        if not isinstance(data, dict) or data.get("errors"):
            raise GitHubError(0, "POST", "graphql", "the closed issues could not be read")
        try:
            return _closed_issues(data["data"]["repository"], repo)
        except (KeyError, TypeError, ValueError) as error:
            raise GitHubError(0, "POST", "graphql", "the closed issues could not be read") from error

    def closed_issues_many(self, owner: str, repos: list[str], since: str) -> dict:
        """`closed_issues` for several repositories, CLOSED_BATCH to a query:
        {repo: the same list `closed_issues` gives, or the GitHubError it
        would have raised}. The same query per repository, asked once for
        many. A repository left out of the answer (GitHub refused its query
        as a whole) is one the caller asks `closed_issues` for."""
        out: dict = {}
        names = list(dict.fromkeys(repos))
        for start in range(0, len(names), CLOSED_BATCH):
            part = names[start:start + CLOSED_BATCH]
            heads = ",".join(f"$n{n}:String!" for n in range(len(part)))
            fields = "".join(f"r{n}:repository(owner:$owner,name:$n{n}){{{_CLOSED_ISSUES}}} " for n in range(len(part)))
            variables = {"owner": owner, "since": since, **{f"n{n}": name for n, name in enumerate(part)}}
            try:
                data = self._graphql("closed_issues_many", {"query": f"query($owner:String!,$since:DateTime!,{heads}){{{fields}}}", "variables": variables})
            except GitHubError:
                continue
            if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
                continue
            failed = {str((error.get("path") or [""])[0]) for error in data.get("errors") or [] if isinstance(error, dict)}
            if "" in failed or (data.get("errors") and not failed):
                continue
            for n, name in enumerate(part):
                try:
                    if f"r{n}" in failed:
                        raise GitHubError(0, "POST", "graphql", "the closed issues could not be read")
                    out[name] = _closed_issues(data["data"][f"r{n}"], name)
                except GitHubError as error:
                    out[name] = error
                except (KeyError, TypeError, ValueError):
                    out[name] = GitHubError(0, "POST", "graphql", "the closed issues could not be read")
        return out

    def comments_many(self, owner: str, wanted: list) -> dict:
        """The comments of several issues or pull requests, (repo, number)
        pairs, in one query per COMMENTS_BATCH: {(repo, number): [comment]}
        as `comments` gives them, oldest first, with the fields the readers
        here use: id, user.login (an app's with `[bot]`, as REST says it),
        body, created_at, updated_at, html_url. Only an item whose every
        comment the query read is in the answer (at most 100); for any
        other, and when GitHub refuses the query, the caller reads
        `comments` itself."""
        out: dict = {}
        pairs = [(str(repo), int(number)) for repo, number in dict.fromkeys(wanted)]
        for start in range(0, len(pairs), COMMENTS_BATCH):
            part = pairs[start:start + COMMENTS_BATCH]
            repos = list(dict.fromkeys(repo for repo, _ in part))
            heads = ",".join(f"$n{n}:String!" for n in range(len(repos)))
            fields = ""
            for n, repo in enumerate(repos):
                items = "".join(f"i{number}:issueOrPullRequest(number:{number}){{... on Issue{{{_COMMENTS}}} ... on PullRequest{{{_COMMENTS}}}}} "
                                for name, number in part if name == repo)
                fields += f"r{n}:repository(owner:$owner,name:$n{n}){{{items}}} "
            variables = {"owner": owner, **{f"n{n}": repo for n, repo in enumerate(repos)}}
            try:
                data = self._graphql("comments_many", {"query": f"query($owner:String!,{heads}){{{fields}}}", "variables": variables})
            except GitHubError:
                continue
            if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
                continue
            failed = [tuple(error.get("path") or ())[:2] for error in data.get("errors") or [] if isinstance(error, dict)]
            if () in failed or (data.get("errors") and not failed):
                continue
            for n, repo in enumerate(repos):
                for name, number in part:
                    if name != repo or any(f[:1] == (f"r{n}",) and (len(f) == 1 or f[1] == f"i{number}") for f in failed):
                        continue
                    try:
                        found = _comments((data["data"][f"r{n}"] or {})[f"i{number}"]["comments"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if found is not None:
                        out[(repo, number)] = found
        return out

    def issue_trust(self, owner: str, repo: str, number: int) -> dict:
        """Who wrote what on an issue, for deciding whose opt-in lines count:
        {author, editors: [login of every editor of the body], comments:
        [{id, author, created_at, body, editors}]}. Raises when any of it
        cannot be read in full; callers must refuse then."""
        query = (
            "query($owner:String!,$name:String!,$number:Int!,$after:String){repository(owner:$owner,name:$name){issue(number:$number){"
            "author{login} userContentEdits(first:100){totalCount nodes{editor{login}}} "
            "comments(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{databaseId author{login} createdAt body "
            "userContentEdits(first:100){totalCount nodes{editor{login}}}}}}}}"
        )
        failure = GitHubError(0, "POST", "graphql", "who wrote the issue and its comments could not be read")
        out = {"author": "", "editors": [], "comments": []}
        after = None
        for _page in range(10):
            data = self._graphql("issue_trust", {"query": query, "variables": {"owner": owner, "name": repo, "number": int(number), "after": after}})
            if not isinstance(data, dict) or data.get("errors"):
                raise failure
            try:
                issue = data["data"]["repository"]["issue"]
                edits = issue["userContentEdits"]
                if edits["totalCount"] > len(edits["nodes"]):
                    raise failure
                out["author"] = (issue.get("author") or {}).get("login") or ""
                out["editors"] = [(node.get("editor") or {}).get("login") or "" for node in edits["nodes"]]
                for node in issue["comments"]["nodes"]:
                    history = node["userContentEdits"]
                    if history["totalCount"] > len(history["nodes"]):
                        raise failure
                    out["comments"].append({
                        "id": int(node["databaseId"]), "author": (node.get("author") or {}).get("login") or "", "created_at": node["createdAt"],
                        "body": node.get("body") or "", "editors": [(edit.get("editor") or {}).get("login") or "" for edit in history["nodes"]],
                    })
                page = issue["comments"]["pageInfo"]
                if not page["hasNextPage"]:
                    return out
                after = page["endCursor"]
            except (KeyError, TypeError, ValueError) as error:
                raise failure from error
        raise failure  # more comments than this reads: refuse rather than guess

    def issue_reads(self, owner: str, repo: str, numbers: list, branches: list) -> dict:
        """The label and title events of several issues or pull requests and
        the pull requests from several branches, ISSUE_BATCH to a query:
        `parse_issue_reads`. What a query could not answer whole is left
        out, and a query GitHub refuses leaves everything of it out: the
        caller reads those with `issue_events` and `pulls_for_branch`."""
        out = {"events": {}, "pulls": {}}
        numbers, branches = list(dict.fromkeys(int(n) for n in numbers)), list(dict.fromkeys(branches))
        wanted = [("e", n) for n in numbers] + [("b", b) for b in branches]
        for start in range(0, len(wanted), ISSUE_BATCH):
            part = wanted[start:start + ISSUE_BATCH]
            some = [n for kind, n in part if kind == "e"]
            names = [b for kind, b in part if kind == "b"]
            variables = {"owner": owner, "name": repo, **{f"b{i}": b for i, b in enumerate(names)}}
            try:
                data = self._graphql("issue_reads", {"query": issue_reads_query(some, names), "variables": variables})
            except GitHubError:
                continue
            found = parse_issue_reads(data, owner, some, names)
            out["events"].update(found["events"])
            out["pulls"].update(found["pulls"])
        return out

    def close_pull(self, owner: str, repo: str, number: int):
        self.request("PATCH", f"repos/{owner}/{repo}/pulls/{int(number)}", body={"state": "closed"})

    def runs_for_sha(self, owner: str, repo: str, sha: str) -> list[dict]:
        """Every Actions workflow run for a commit (the first 100)."""
        page = self.get(f"repos/{owner}/{repo}/actions/runs", head_sha=sha, per_page=100)
        return (page or {}).get("workflow_runs", [])

    def run_jobs(self, owner: str, repo: str, run_id: int) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}/jobs", {"filter": "latest"}, key="jobs", max_pages=2)

    def releases(self, owner: str, repo: str) -> list[dict]:
        return self.get(f"repos/{owner}/{repo}/releases", per_page=5) or []

    def issues(self, owner: str, repo: str, labels: str | None = None, state: str = "open", since: str | None = None) -> list[dict]:
        params = {"state": state, "labels": labels, "since": since}
        return [i for i in self.paginate(f"repos/{owner}/{repo}/issues", params) if "pull_request" not in i]

    def labelled_issues_graphql(self, owner: str, repo: str, label: str, *, strict: bool = False) -> list[dict]:
        """The repository's issues with `label`, open and closed, newest
        first, at most 100, read through GraphQL and shaped as the REST list
        gives them ({number, title, state, user: {login}, labels}). For when
        the REST list has not caught up with an issue just made (on
        2026-12-02 it left out every issue of the last half hour, and each
        tick made its ledgers again). A bot's login carries `[bot]`, as REST
        writes it. Strict discovery requires complete, validated pagination
        within fifty pages. Raises GitHubError when it cannot be read."""
        query = (
            "query($owner:String!,$name:String!,$label:String!){repository(owner:$owner,name:$name){issues(first:100,labels:[$label],"
            "states:[OPEN,CLOSED],orderBy:{field:CREATED_AT,direction:DESC}){nodes{number title state author{__typename login}}}}}"
        )
        if strict:
            query = query.replace("$label:String!", "$label:String!,$cursor:String")
            query = query.replace("issues(first:100,", "issues(first:100,after:$cursor,")
            query = query.replace("nodes{number", "pageInfo{hasNextPage endCursor}nodes{number")
        variables = {"owner": owner, "name": repo, "label": label}
        if strict:
            variables["cursor"] = None
        try:
            out = []
            cursors, numbers = set(), set()
            for _ in range(50 if strict else 1):
                data = self._graphql("labelled_issues_graphql", {"query": query, "variables": variables})
                if not isinstance(data, dict) or data.get("errors"):
                    raise TypeError
                connection = data["data"]["repository"]["issues"]
                nodes = connection["nodes"]
                if strict and (not isinstance(nodes, list) or len(nodes) > 100):
                    raise TypeError
                for node in nodes:
                    author = node.get("author") or {}
                    if strict and (type(node["number"]) is not int or node["number"] <= 0 or node["number"] in numbers
                                   or not isinstance(node["title"], str) or not node["title"] or node["state"] not in ("OPEN", "CLOSED")
                                   or (node.get("author") is not None and (not isinstance(author, dict)
                                       or not isinstance(author.get("login"), str) or not author["login"]
                                       or not isinstance(author.get("__typename"), str)))):
                        raise TypeError
                    login = str(author.get("login") or "")
                    if author.get("__typename") == "Bot" and login and not login.endswith("[bot]"):
                        login += "[bot]"
                    numbers.add(node["number"])
                    out.append({"number": int(node["number"]), "title": str(node.get("title") or ""), "state": str(node.get("state") or "").lower(),
                                "user": {"login": login}, "labels": [{"name": label}]})
                if not strict:
                    return out
                page = connection["pageInfo"]
                if (not isinstance(page, dict) or type(page.get("hasNextPage")) is not bool or "endCursor" not in page
                        or (page["endCursor"] is not None and not isinstance(page["endCursor"], str))):
                    raise TypeError
                if not page["hasNextPage"]:
                    return out
                cursor = page.get("endCursor")
                if not isinstance(cursor, str) or not cursor or cursor in cursors:
                    raise TypeError
                cursors.add(cursor)
                variables["cursor"] = cursor
            raise ValueError("state discovery pagination exhausted")
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise GitHubError(0, "POST", "graphql", "the labelled issues could not be read") from error

    def labelled_issue_numbers_graphql(self, owner: str, repo: str, label: str | None, state: str = "all") -> list[tuple[int, str, str]]:
        """[(number, created_at, state)] of the repository's newest issues
        (at most 100) with `label` (any when None), open, closed or both
        (`state`: open, closed, all), through GraphQL: what the REST list
        may not show yet (on 2026-12-02 it left new issues out for hours
        while GraphQL listed them). Raises GitHubError when it cannot be read."""
        states = {"open": "[OPEN]", "closed": "[CLOSED]"}.get(state, "[OPEN,CLOSED]")
        labels = "labels:[$label]," if label else ""
        query = (f"query($owner:String!,$name:String!{',$label:String!' if label else ''}){{repository(owner:$owner,name:$name){{issues(first:100,{labels}"
                 f"states:{states},orderBy:{{field:CREATED_AT,direction:DESC}}){{nodes{{number createdAt state}}}}}}}}")
        variables = {"owner": owner, "name": repo, **({"label": label} if label else {})}
        data = self._graphql("labelled_issue_numbers_graphql", {"query": query, "variables": variables})
        try:
            if not isinstance(data, dict) or data.get("errors"):
                raise TypeError
            return [(int(node["number"]), str(node["createdAt"]), str(node.get("state") or "").lower())
                    for node in data["data"]["repository"]["issues"]["nodes"]]
        except (KeyError, TypeError, ValueError) as error:
            raise GitHubError(0, "POST", "graphql", "the labelled issues could not be read") from error

    def issue(self, owner: str, repo: str, number: int) -> dict:
        return self.get(f"repos/{owner}/{repo}/issues/{int(number)}")

    def issue_events(self, owner: str, repo: str, number: int) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/issues/{int(number)}/events")

    def repo_comments(self, owner: str, repo: str, since: str) -> list[dict]:
        """Every issue comment of a repository updated since `since`, oldest
        change first, at most 300: one read per repository."""
        return self.paginate(f"repos/{owner}/{repo}/issues/comments", {"since": since, "sort": "updated", "direction": "asc"}, max_pages=3)

    def comments(self, owner: str, repo: str, number: int, since: str | None = None) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/issues/{int(number)}/comments", {"since": since})

    def pull(self, owner: str, repo: str, number: int) -> dict:
        return self.get(f"repos/{owner}/{repo}/pulls/{int(number)}")

    def pulls_for_branch(self, owner: str, repo: str, branch: str, state: str = "all") -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/pulls", {"state": state, "head": f"{owner}:{branch}"})

    def open_pulls(self, owner: str, repo: str) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/pulls", {"state": "open"}, max_pages=10)

    def tree_paths(self, owner: str, repo: str, ref: str) -> list[str]:
        """Every file path at `ref` (GitHub's recursive tree; a tree GitHub
        cut short is what it returned)."""
        data = self.get(f"repos/{owner}/{repo}/git/trees/{urllib.parse.quote(ref)}", recursive="1")
        return [entry["path"] for entry in (data or {}).get("tree") or [] if entry.get("type") == "blob" and isinstance(entry.get("path"), str)]

    def file_text(self, owner: str, repo: str, path: str, ref: str) -> tuple[str | None, str | None]:
        """(the file's text, its blob sha) at `ref`, or (None, None) if there is none."""
        try:
            data = self.get(f"repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}", ref=ref)
        except GitHubError as error:
            if error.status == 404:
                return None, None
            raise
        if not isinstance(data, dict) or data.get("type") != "file" or data.get("encoding") != "base64":
            raise GitHubError(0, "GET", path, "not a file")
        return base64.b64decode(data.get("content") or "").decode("utf-8"), data.get("sha")

    def file_bytes(self, owner: str, repo: str, path: str, ref: str, most: int) -> bytes | None:
        """A file's bytes at `ref` (a picture), or None if there is none or it
        is larger than `most`. The contents API carries files up to 1 MB;
        a larger one comes from its blob."""
        try:
            data = self.get(f"repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}", ref=ref)
        except GitHubError as error:
            if error.status == 404:
                return None
            raise
        if not isinstance(data, dict) or data.get("type") != "file" or not isinstance(data.get("size"), int) or data["size"] > most:
            return None
        if data.get("encoding") == "base64" and data.get("content"):
            return base64.b64decode(data["content"])
        blob = self.get(f"repos/{owner}/{repo}/git/blobs/{urllib.parse.quote(str(data.get('sha') or ''))}")
        if not isinstance(blob, dict) or blob.get("encoding") != "base64":
            return None
        return base64.b64decode(blob.get("content") or "")

    def branch_sha(self, owner: str, repo: str, branch: str) -> str | None:
        try:
            data = self.get(f"repos/{owner}/{repo}/git/ref/heads/{urllib.parse.quote(branch, safe='/')}")
        except GitHubError as error:
            if error.status == 404:
                return None
            raise
        return ((data or {}).get("object") or {}).get("sha")

    def create_branch(self, owner: str, repo: str, branch: str, sha: str) -> dict:
        return self.request("POST", f"repos/{owner}/{repo}/git/refs", body={"ref": f"refs/heads/{branch}", "sha": sha})

    def put_file(self, owner: str, repo: str, path: str, branch: str, text: str, message: str, sha: str | None = None) -> dict:
        """Create or replace one file on a branch (the contents API): one commit."""
        body = {"message": message, "content": base64.b64encode(text.encode("utf-8")).decode("ascii"), "branch": branch}
        if sha:
            body["sha"] = sha
        return self.request("PUT", f"repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}", body=body)

    def delete_file(self, owner: str, repo: str, path: str, branch: str, message: str, sha: str) -> dict:
        """Delete one file on a branch (the contents API): one commit. `sha`
        is the file's blob sha on that branch; GitHub refuses another."""
        return self.request("DELETE", f"repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}",
                            body={"message": message, "sha": sha, "branch": branch})

    def check_runs(self, owner: str, repo: str, sha: str) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/commits/{sha}/check-runs", {"filter": "latest"}, key="check_runs")

    def workflow_paths(self, owner: str, repo: str, ref: str) -> list[str]:
        """The workflow files at `ref` (`.github/workflows/*`); none when the
        directory is not there."""
        try:
            data = self.get(f"repos/{owner}/{repo}/contents/.github/workflows", ref=ref)
        except GitHubError as error:
            if error.status == 404:
                return []
            raise
        if not isinstance(data, list):
            raise GitHubError(0, "GET", ".github/workflows", "not a directory")
        return [entry["path"] for entry in data if entry.get("type") == "file" and isinstance(entry.get("path"), str)]

    def required_checks(self, owner: str, repo: str, branch: str) -> set[str]:
        """The names of the checks `branch` requires: its branch protection's
        and every ruleset's that applies to it (both readable with read
        access)."""
        names: set[str] = set()
        protection = (self.get(f"repos/{owner}/{repo}/branches/{urllib.parse.quote(branch, safe='')}") or {}).get("protection") or {}
        required = protection.get("required_status_checks") or {}
        names.update(c for c in required.get("contexts") or [] if isinstance(c, str))
        names.update(c["context"] for c in required.get("checks") or [] if isinstance(c, dict) and isinstance(c.get("context"), str))
        try:
            rules = self.paginate(f"repos/{owner}/{repo}/rules/branches/{urllib.parse.quote(branch, safe='')}", max_pages=5)
        except GitHubError as error:
            # A private repository on a plan without rulesets answers 403 or
            # 404: it has none. (GitHub enforces whatever it requires at the
            # merge anyway; this only decides when to ask for one.)
            if error.status not in (403, 404):
                raise
            rules = []
        for rule in rules:
            if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                for check in (rule.get("parameters") or {}).get("required_status_checks") or []:
                    if isinstance(check, dict) and isinstance(check.get("context"), str):
                        names.add(check["context"])
        return names

    def statuses(self, owner: str, repo: str, sha: str) -> list[dict]:
        """The latest commit status per context."""
        return self.paginate(f"repos/{owner}/{repo}/commits/{sha}/status", key="statuses")

    def path_changed_since(self, owner: str, repo: str, path: str, since: str) -> bool:
        """Did any commit on the default branch touch `path` since `since`?"""
        # `get(path, **params)` takes the URL as `path`, so the query's own `path` goes in a dict.
        return bool(self.request("GET", f"repos/{owner}/{repo}/commits", {"path": path, "since": since, "per_page": "1"}))

    def commit(self, owner: str, repo: str, sha: str) -> dict:
        return self.get(f"repos/{owner}/{repo}/commits/{sha}")

    def workflow_runs(self, owner: str, repo: str, workflow: str | None = None, created: str | None = None) -> list[dict]:
        """The latest 100 runs, newest first (one page on purpose)."""
        path = f"repos/{owner}/{repo}/actions/runs"
        if workflow:
            path = f"repos/{owner}/{repo}/actions/workflows/{workflow}/runs"
        page = self.get(path, per_page=100, created=created)
        return (page or {}).get("workflow_runs", [])

    def workflow_runs_since(self, owner: str, repo: str, workflow: str, since: str, max_pages: int = 10) -> tuple[list[dict], bool]:
        """(every run of one workflow file created at or after `since`, an
        API timestamp; whether that is all of them). GitHub answers such a
        question with at most 1000 runs."""
        runs = self.paginate(f"repos/{owner}/{repo}/actions/workflows/{workflow}/runs", {"created": f">={since}"}, key="workflow_runs", max_pages=max_pages)
        return runs, len(runs) < max_pages * 100

    def compare_status(self, owner: str, repo: str, base: str, head: str) -> str:
        """How `head` stands to `base`: ahead, identical, behind or diverged
        (GitHub's compare; a pin's tag at or after a merge is `ahead` or
        `identical`)."""
        base = urllib.parse.quote(base, safe="")
        found = self.get(f"repos/{owner}/{repo}/compare/{base}...{head}", per_page=1)
        return str((found or {}).get("status") or "")

    def compare_diff(self, owner: str, repo: str, base: str, head: str, max_bytes: int) -> tuple[str, bool]:
        base = urllib.parse.quote(base, safe="")
        return self.text(f"repos/{owner}/{repo}/compare/{base}...{head}", "application/vnd.github.diff", max_bytes)

    def job_log_tail(self, owner: str, repo: str, job_id: int, tail_bytes: int) -> str:
        """The end of an Actions job log.

        The API answers with a redirect to a storage host. It is followed by
        hand and WITHOUT the Authorization header: the token must never be
        sent to another host.
        """
        response = self._open("GET", self._url(f"repos/{owner}/{repo}/actions/jobs/{int(job_id)}/logs"), follow=False)
        location = response.headers.get("Location") if response.status in (301, 302, 303, 307, 308) else None
        if not location:
            body = response.read(4 * 1024 * 1024)
        else:
            if not location.startswith("https://"):
                raise GitHubError(0, "GET", "job logs", "unexpected log redirect")
            plain = urllib.request.Request(location, headers={"User-Agent": "agents-control"})
            with urllib.request.urlopen(plain, timeout=self.timeout) as blob:
                body = blob.read(8 * 1024 * 1024)
        return body[-tail_bytes:].decode("utf-8", "replace")

    def run_artifact(self, owner: str, repo: str, run_id: int, name: str) -> dict | None:
        """The run's artifact of that name that has not expired, or None."""
        page = self.get(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}/artifacts", name=name, per_page=10)
        for artifact in (page or {}).get("artifacts") or []:
            if artifact.get("name") == name and not artifact.get("expired") and isinstance(artifact.get("id"), int):
                return artifact
        return None

    def run_artifacts(self, owner: str, repo: str, run_id: int) -> list[dict]:
        """The run's artifacts that have not expired (the first 100)."""
        page = self.get(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}/artifacts", per_page=100)
        return [a for a in (page or {}).get("artifacts") or [] if isinstance(a, dict) and not a.get("expired") and isinstance(a.get("id"), int)]

    def artifact_zip(self, owner: str, repo: str, artifact_id: int, max_bytes: int) -> bytes:
        """An artifact's zip. As for a job's log, the API answers with a
        redirect to a storage host, which is followed by hand and WITHOUT the
        Authorization header. More than `max_bytes` is an error."""
        response = self._open("GET", self._url(f"repos/{owner}/{repo}/actions/artifacts/{int(artifact_id)}/zip"), follow=False)
        location = response.headers.get("Location") if response.status in (301, 302, 303, 307, 308) else None
        if not location:
            body = response.read(max_bytes + 1)
        else:
            if not location.startswith("https://"):
                raise GitHubError(0, "GET", "artifact", "unexpected artifact redirect")
            plain = urllib.request.Request(location, headers={"User-Agent": "agents-control"})
            with urllib.request.urlopen(plain, timeout=self.timeout) as blob:
                body = blob.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise GitHubError(0, "GET", "artifact", "artifact too large")
        return body

    # ----------------------------------------------------------- writes

    def add_labels(self, owner: str, repo: str, number: int, labels: list[str]):
        """Adds labels; GitHub creates a label that does not exist yet."""
        return self.request("POST", f"repos/{owner}/{repo}/issues/{int(number)}/labels", body={"labels": list(labels)})

    def remove_label(self, owner: str, repo: str, number: int, label: str) -> bool:
        try:
            self.request("DELETE", f"repos/{owner}/{repo}/issues/{int(number)}/labels/{urllib.parse.quote(label, safe='')}")
            return True
        except GitHubError as error:
            if error.status == 404:
                return False
            raise

    def ensure_label(self, owner: str, repo: str, name: str, color: str, description: str):
        try:
            self.request("POST", f"repos/{owner}/{repo}/labels", body={"name": name, "color": color, "description": description})
        except GitHubError as error:
            if error.status != 422:  # 422: it already exists
                raise

    def comment(self, owner: str, repo: str, number: int, body: str) -> dict:
        return self.request("POST", f"repos/{owner}/{repo}/issues/{int(number)}/comments", body={"body": body})

    def update_comment(self, owner: str, repo: str, comment_id: int, body: str) -> dict:
        return self.request("PATCH", f"repos/{owner}/{repo}/issues/comments/{int(comment_id)}", body={"body": body})

    def create_issue(self, owner: str, repo: str, title: str, body: str, labels: list[str], assignees: list[str] | None = None,
                     milestone: int | None = None) -> dict:
        payload = {"title": title, "body": body, "labels": list(labels)}
        if assignees:
            payload["assignees"] = list(assignees)
        if milestone:
            payload["milestone"] = int(milestone)
        return self.request("POST", f"repos/{owner}/{repo}/issues", body=payload)

    def repo_labels(self, owner: str, repo: str) -> list[dict]:
        """The repository's labels: [{name, description}]."""
        return [{"name": label.get("name"), "description": label.get("description") or ""}
                for label in self.paginate(f"repos/{owner}/{repo}/labels", {"per_page": 100}, max_pages=3) if isinstance(label, dict)]

    def open_milestones(self, owner: str, repo: str) -> list[dict]:
        """The repository's open milestones: [{number, title, due_on}]."""
        return [{"number": m.get("number"), "title": m.get("title"), "due_on": m.get("due_on")}
                for m in self.paginate(f"repos/{owner}/{repo}/milestones", {"state": "open", "per_page": 100}, max_pages=2) if isinstance(m, dict)]

    def assign(self, owner: str, repo: str, number: int, logins: list[str]) -> dict:
        """Add assignees to an issue (GitHub leaves out anyone who may not be assigned)."""
        return self.request("POST", f"repos/{owner}/{repo}/issues/{int(number)}/assignees", body={"assignees": list(logins)})

    def close_issue(self, owner: str, repo: str, number: int, reason: str = "completed") -> dict:
        """Close an issue, as `completed` or `not_planned`."""
        return self.request("PATCH", f"repos/{owner}/{repo}/issues/{int(number)}", body={"state": "closed", "state_reason": reason})

    def update_issue(self, owner: str, repo: str, number: int, body: str) -> dict:
        """Replace an issue's body. GitHub notifies nobody of an edit."""
        return self.request("PATCH", f"repos/{owner}/{repo}/issues/{int(number)}", body={"body": body})

    def merge(self, owner: str, repo: str, number: int, sha: str, method: str, title: str = "", message: str = "") -> dict:
        """Merge only if the head is still `sha` (GitHub answers 409 otherwise).

        The commit's title and message are given explicitly: left to GitHub,
        a squash takes them from the pull request's commits, which an agent
        wrote."""
        body = {"sha": sha, "merge_method": method}
        if title:
            body["commit_title"] = title
        if message:
            body["commit_message"] = message
        return self.request("PUT", f"repos/{owner}/{repo}/pulls/{int(number)}/merge", body=body)

    def create_pull(self, owner: str, repo: str, title: str, body: str, head: str, base: str) -> dict:
        return self.request("POST", f"repos/{owner}/{repo}/pulls", body={"title": title, "body": body, "head": head, "base": base})

    def delete_run_artifacts(self, owner: str, repo: str, run_id: int, keep=()) -> int:
        """Remove a run's artifacts once they have been used (they hold a
        checkout and a prompt), except those whose ids are in `keep`.
        Returns how many were removed."""
        removed = 0
        for artifact in self.paginate(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}/artifacts", key="artifacts"):
            if int(artifact["id"]) in set(keep or ()):
                continue
            self.request("DELETE", f"repos/{owner}/{repo}/actions/artifacts/{int(artifact['id'])}")
            removed += 1
        return removed

    def delete_branch(self, owner: str, repo: str, branch: str):
        self.request("DELETE", f"repos/{owner}/{repo}/git/refs/heads/{urllib.parse.quote(branch, safe='/')}")

    def dispatch(self, owner: str, repo: str, workflow: str, ref: str, inputs: dict, details: bool = False) -> int:
        """Start a workflow_dispatch run. Every input is sent as a string.
        With `details`, GitHub is asked for the new run's id
        (`return_run_details`): that id, or 0 when it gave none."""
        body = {"ref": ref, "inputs": {k: str(v) for k, v in inputs.items()}}
        if details:
            body["return_run_details"] = True
        answer = self.request("POST", f"repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches", body=body)
        found = answer.get("workflow_run_id") if isinstance(answer, dict) else None
        return int(found) if isinstance(found, int) and not isinstance(found, bool) and found > 0 else 0
