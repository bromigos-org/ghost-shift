"""The one place this repo talks to GitHub.

Every script goes through `GitHub`, so the tests can swap in a fake with the
same methods. Standard library only (urllib). The token is never printed:
errors carry the method, the path and GitHub's message, nothing else.
"""

from __future__ import annotations

import base64
import collections
import concurrent.futures
import http.client
import io
import json
import re
import ssl
import sys
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import weakref
from datetime import datetime, timedelta, timezone

__all__ = ["GitHub", "GitHubError", "RateLimited", "OutOfTime", "ACTIONS_BOT", "WEB", "API", "api", "limit_wait"]

# GitHub's own addresses. Never GITHUB_SERVER_URL or GITHUB_API_URL where GitHub is meant: a job on
# the lab forge has those set to the forge's (they say the server the job runs on).
WEB = "https://github.com"
API = "https://api.github.com"
# A test's own stand-in for GitHub's API, set in the test's own process (mock.patch.object) and
# nowhere else: no environment variable, so no step can point a later step's token anywhere.
_test_api: str | None = None


def api() -> str:
    """GitHub's API address: `API`, or a test's own server (`_test_api`)."""
    return _test_api or API

# The author of everything a workflow writes with its own GITHUB_TOKEN.
ACTIONS_BOT = "github-actions[bot]"

# Were these comments ever edited? (`edited_comments`) The one read by a node's id that is still asked once a repository has moved (`_stays`):
# an id doesn't say whose it is, and this says of a comment only when it was edited. Its ids are those of ledger lines just read.
_EDITED = "query($ids:[ID!]!){nodes(ids:$ids){id __typename ... on IssueComment{lastEditedAt}}}"
# Who edited a ticket's text (`issue_edits`), and who wrote and edited all of it (`issue_trust`): only GraphQL says it, and that is a POST.
# The two a client that reads what stayed behind may ask of a repository that moved (`_stays`), word for word: scripts/reopen.py needs them.
_TICKET_EDITS = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){issue(number:$number){"
    "userContentEdits(first:100){totalCount nodes{editedAt deletedAt editor{login}}}}}}"
)
_TICKET_TRUST = (
    "query($owner:String!,$name:String!,$number:Int!,$after:String){repository(owner:$owner,name:$name){issue(number:$number){"
    "author{login} userContentEdits(first:100){totalCount nodes{editor{login}}} "
    "comments(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{databaseId author{login} createdAt body "
    "userContentEdits(first:100){totalCount nodes{editor{login}}}}}}}}"
)
# Which of these workflow runs have a job of this name going now (`runs_in_job`): one query for up to 50 runs.
_IN_JOB = ("query($ids:[ID!]!,$name:String!){nodes(ids:$ids){id __typename ... on WorkflowRun{checkSuite{"
           "checkRuns(first:1,filterBy:{checkName:$name,status:IN_PROGRESS}){totalCount}}}}}")

_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')
_COMMIT = re.compile(r"[0-9a-f]{7,40}")


def about(path: str, query: bytes | None = None) -> str:
    """The repository a request is about, by name: its path's, or the one its
    GraphQL query's variables name; `several` when they name more than one,
    `none` for the organisation's own. For counting, never a decision."""
    if query is None:
        found = re.search(r"/repos/[^/]+/([^/]+)", path)
        return urllib.parse.unquote(found.group(1)) if found else "none"
    try:
        variables = json.loads(query).get("variables") or {}
        names = {v for k, v in variables.items() if re.fullmatch(r"name|n[0-9]+", k) and isinstance(v, str)}
    except (ValueError, AttributeError):
        return "none"
    return names.pop() if len(names) == 1 else "several" if names else "none"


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
# How long GitHub has for the short question whether it is there (`GitHub._there`).
THERE_SECONDS = 10.0
# The modules that only pass a read on (the client, its batching, its
# remembering): `call_site` looks past them for who asked.
_PASS_ON = ("github", "batchreads", "readonce", "kept", "plancost", "readahead", "incremental")


def call_site() -> str:
    """`<module>.<function>` of the first caller outside the client and the
    modules that pass its reads on (_PASS_ON), or '-'. For counting the
    calls by who asked; never a decision."""
    try:
        frame = sys._getframe(2)
        while frame is not None:
            module = frame.f_globals.get("__name__", "").rsplit(".", 1)[-1]
            if module not in _PASS_ON:
                return f"{module}.{frame.f_code.co_name}"[:80]
            frame = frame.f_back
    except Exception:  # noqa: BLE001 - a measurement
        pass
    return "-"


# Repositories to one query of `closed_issues_many`, and issues or pull
# requests to one of `comments_many`. Ten repositories were one query until
# 2026-12-23: by then GitHub answered it with RESOURCE_LIMITS_EXCEEDED for
# each of the ten, on every tick. Five took 2 to 6 s, three 1 to 5 s.
CLOSED_BATCH = 3
FILES_BATCH = 40          # files read in one query (`files_many`)
BEHIND_BATCH = 25         # pull requests compared with their base in one query (`behind_many`)
COMMENTS_BATCH = 40

_CLOSED_ISSUES = (
    "issues(states:CLOSED,first:100,filterBy:{since:$since},orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number title closedAt stateReason "
    "labels(first:30){nodes{name}} timelineItems(itemTypes:[CLOSED_EVENT],last:1){nodes{... on ClosedEvent{actor{login} closer{__typename "
    "... on PullRequest{number author{login} headRefName repository{name}} ... on Commit{oid}}}}}}}"
)
# A closed issue or pull request, with what the readers of `closed_items` use of REST's.
_CLOSED_TITLE = "number title url createdAt updatedAt closedAt labels(first:100){nodes{name}}"
_CLOSED_ITEM = _CLOSED_TITLE + " authorAssociation author{__typename login} assignees(first:10){nodes{login}} comments{totalCount}"
CLOSED_PAGES = 200                    # of 100, in one `closed_items` list: more than that is an error, never a shorter list
_COMMENTS = "comments(first:100){totalCount pageInfo{hasNextPage} nodes{databaseId body createdAt updatedAt url author{__typename login}}}"

# Issues and branches to one query of `issue_reads`.
_naming = threading.local()           # the name this thread's query goes by (`_graphql`)
ISSUE_BATCH = 40
# Events one query of `issue_reads` can be trusted with. GitHub gives 310 timeline events a query and cuts the rest without
# a word: no error, no further page, and its own counts say 310 too. Measured on 2026-12-23 on two repositories in any order:
# 78 of 207 tickets came back short or empty, and each was then read alone.
EVENTS_MOST = 300
# Tickets to one query of who wrote and edited them (`who_wrote_many`), with their comments and without, and queries at once.
# On 2026-12-23 ten with comments took 2 s and twenty up to 6; forty without took 1. One by one each took 0.4.
WHO_BATCH = 10
EDITS_BATCH = 40
WHO_AT_ONCE = 4
_ACTOR = "actor{__typename login}"
_TIMELINE = ("timelineItems(itemTypes:[LABELED_EVENT,UNLABELED_EVENT,RENAMED_TITLE_EVENT],first:100){pageInfo{hasNextPage} nodes{__typename "
             f"... on LabeledEvent{{createdAt {_ACTOR} label{{name}}}} ... on UnlabeledEvent{{createdAt {_ACTOR} label{{name}}}} "
             f"... on RenamedTitleEvent{{createdAt {_ACTOR} previousTitle currentTitle}}}}}}")
_BRANCH_PULLS = ("states:[OPEN,CLOSED,MERGED],first:100,orderBy:{field:CREATED_AT,direction:DESC}){pageInfo{hasNextPage} "
                 "nodes{number state createdAt closedAt mergedAt headRefName headRefOid headRepositoryOwner{login} headRepository{nameWithOwner} "
                 "author{__typename login} labels(first:20){nodes{name}}}}")
_EVENT_KINDS = {"LabeledEvent": "labeled", "UnlabeledEvent": "unlabeled", "RenamedTitleEvent": "renamed"}


def rest_login(actor) -> str:
    """A GraphQL actor's login as REST says it: an app's ends in `[bot]`
    (GraphQL leaves that off); none is ''."""
    if not isinstance(actor, dict) or not actor.get("login"):
        return ""
    login = str(actor["login"])
    return f"{login}[bot]" if actor.get("__typename") == "Bot" and not login.endswith("[bot]") else login


def _closed_item(node: dict, issue: bool) -> dict:
    """One of `closed_items`, as REST's list has it."""
    out = {"number": int(node["number"]), "title": node["title"], "body": node.get("body"), "state": "closed", "html_url": node["url"],
           "labels": [{"name": label["name"]} for label in node["labels"]["nodes"]], "created_at": node["createdAt"], "updated_at": node["updatedAt"], "closed_at": node["closedAt"]}
    if "author" in node:                    # asked for more than its title
        out.update(user={"login": rest_login(node["author"])} if node["author"] else None, author_association=node["authorAssociation"],
                   assignees=[{"login": a["login"]} for a in node["assignees"]["nodes"]], comments=node["comments"]["totalCount"])
    if issue:
        return {**out, "state_reason": str(node["stateReason"]).lower() if node["stateReason"] else None}
    return {**out, "draft": node["isDraft"], "head": {"ref": node["headRefName"]}, "pull_request": {"url": node["url"], "merged_at": node["mergedAt"]}}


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


_EDITS = "userContentEdits(first:100){totalCount nodes{editedAt deletedAt editor{login}}} "
_WHO_COMMENTS = ("comments(first:100){pageInfo{hasNextPage} nodes{databaseId author{login} createdAt body "
                 "userContentEdits(first:100){totalCount nodes{editor{login}}}}}")


def _whole(edits: dict) -> list:
    """The nodes of an edit history, or an error when it is longer than was read."""
    if edits["totalCount"] > len(edits["nodes"]):
        raise ValueError("longer than was read")
    return edits["nodes"]


def _edits_of(issue: dict) -> list[dict]:
    """`issue_edits`' answer, from GitHub's."""
    return [{"at": n["editedAt"], "deleted_at": n.get("deletedAt"), "editor": (n.get("editor") or {}).get("login") or ""} for n in _whole(issue["userContentEdits"])]


def _trust_comments(nodes: list) -> list[dict]:
    """The comments of `issue_trust`'s answer, from GitHub's."""
    return [{"id": int(node["databaseId"]), "author": (node.get("author") or {}).get("login") or "", "created_at": node["createdAt"],
             "body": node.get("body") or "", "editors": [(edit.get("editor") or {}).get("login") or "" for edit in _whole(node["userContentEdits"])]}
            for node in nodes]


def parse_who_wrote(data, numbers: list) -> dict:
    """GitHub's answer to one query of `who_wrote_many`. A ticket whose answer is missing, in error, not whole, or doesn't
    agree with itself is left out: nothing is known of it, and the caller asks for it alone."""
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict) or not isinstance(data["data"].get("repository"), dict):
        return {}
    errors = [tuple(error.get("path") or ()) if isinstance(error, dict) else () for error in data.get("errors") or []]
    if any(len(path) < 2 for path in errors):
        return {}
    broken, out = {path[1] for path in errors}, {}
    for number in numbers:
        issue = data["data"]["repository"].get(f"i{number}")
        try:
            if f"i{number}" in broken or issue["number"] != number:
                continue
            edits = _edits_of(issue)
            # GitHub can answer a part of a batch from before the rest (agentlib/batchreads.py): the text's own last edit must be among them.
            if issue["lastEditedAt"] is not None and issue["lastEditedAt"] not in [edit["at"] for edit in edits]:
                continue
            found = {"title": issue["title"], "body": issue.get("body") or "", "updated_at": issue["updatedAt"], "issue_edits": edits}
            if "comments" in issue:
                if issue["comments"]["pageInfo"]["hasNextPage"]:
                    continue
                found["issue_trust"] = {"author": (issue.get("author") or {}).get("login") or "", "editors": [edit["editor"] for edit in edits],
                                        "comments": _trust_comments(issue["comments"]["nodes"])}
            out[number] = found
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def _events_given(data, numbers: list) -> int:
    """How many timeline events GitHub put into one answer to `issue_reads_query`."""
    repository = (data.get("data") or {}).get("repository") if isinstance(data, dict) else None
    items = [repository.get(f"e{int(number)}") for number in numbers] if isinstance(repository, dict) else []
    return sum(len((item.get("timelineItems") or {}).get("nodes") or []) for item in items if isinstance(item, dict))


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
                    # token: control#989, #996-#998 on 2 Dec 2026, "applied by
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
                              "labels": [{"name": str(label.get("name") or "")} for label in ((node.get("labels") or {}).get("nodes") or [])
                                         if isinstance(label, dict)],
                              "head": {"ref": node["headRefName"], "sha": node.get("headRefOid"), "repo": {"full_name": head_repo} if head_repo else None}})
        except (KeyError, TypeError, ValueError):
            continue
        out["pulls"][branch] = pulls
    return out


# The control repository's completed workflow runs the session store keeps
# (ticket 732 follow-up; migration 077), by (repository in lower case, run id),
# for this process: `workflow_run` answers from here first. Seeded from the
# ledgers' file the tick's fetch step or a run's `ledgers` job left
# (agentlib/ledgerread.py `use_runs`); empty: every run is GitHub's, as before.
# KEPT_COUNTS: how many were answered from here and how many asked of GitHub.
KEPT_RUNS: dict = {}
# The runs on the lab's forge that wrote ledger lines in the session store, by run id, for this process
# (agentlib/ledgerread.py `learn_forge_runs`): {(repository in lower case, run id): ForgeRun}. The forge counts its runs by
# itself, so their numbers are never asked of GitHub.
FORGE_RUNS: dict = {}
# GitHub's runs that a run on the forge was asked for and can't look up: the store keeps none of that number. (repository in lower case, run id).
UNPROVEN_RUNS: set = set()
# When the newest ledger line that names such a run was written (`unproven_line`): a run began before it wrote.
UNPROVEN_AT: dict = {}
# The store's runs were not all read this time (scripts/ledgers_fetch.py `fetch_runs`).
KEPT_SHORT: set = set()
# What GitHub said of an ended run that the store should have and hasn't, by its number: this tick names them, for a tick on the forge can't ask.
NOT_KEPT: dict = {}


def unproven_line(repo: str, run: int, at: datetime | None) -> None:
    """A line written `at` names this run, which may be one of UNPROVEN_RUNS. None: nobody knows when, so it may be new."""
    key = (str(repo).lower(), int(run))
    if key in UNPROVEN_RUNS:
        latest = datetime.max.replace(tzinfo=timezone.utc)
        UNPROVEN_AT[key] = max(UNPROVEN_AT.get(key) or at or latest, at or latest)


class ForgeRun(dict):
    """A run of ours on the lab's forge, in the shape of GitHub's, by the store's word alone: the account broker proved it to
    be of one of our workflow files, on the default branch, before the store kept a line of it. A type of its own, so that
    no answer of GitHub's is ever one (agentlib/starts.py `run_checks_out`). `wrote`: the second of each line the store has
    from it. Only a line of one of those seconds is its: no comment is, for the forge's runs write none a reader takes.
    `started`: what the broker started it for, as `markers.parse_run_name` says it; None when nobody kept that."""

    def __init__(self, run: int, path: str):
        super().__init__(id=run, path=path, status="completed")
        self.wrote: set = set()
        self.started: dict | None = None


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


_UNEXPECTED_INPUTS = re.compile(r"Unexpected inputs provided: \[([^\]]{0,2000})\]")


def unexpected_empty(error: "GitHubError", inputs: dict) -> tuple:
    """The inputs a dispatch's 422 says the workflow does not take, when
    every one of them is empty in `inputs` (so leaving them out changes
    nothing); () otherwise, or for any other error."""
    if getattr(error, "status", 0) != 422:
        return ()
    found = _UNEXPECTED_INPUTS.search(str(getattr(error, "message", "") or ""))
    names = tuple(dict.fromkeys(re.findall(r"[A-Za-z_][A-Za-z0-9_-]{0,99}", found.group(1)))) if found else ()
    if not names or any(name not in inputs or str(inputs[name]).strip() for name in names):
        return ()
    return names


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
# A 403 or 429 whose message says it is the rate limit, with no headers that
# say when it ends (a proxy's answer, a header GitHub left out): taken as the
# limit for this long, so the caller stops between steps instead of failing
# (2026-12-12: Act failed a tick on "403 API rate limit exceeded for
# installation"). GitHub's words: "API rate limit exceeded", "You have
# exceeded a secondary rate limit".
UNSAID_LIMIT_SECONDS = 60.0
_LIMIT_WORDS = re.compile(r"rate limit", re.IGNORECASE)
# How long after a client is made its App installation token is still good
# for a wait to end in (GitHub's tokens last 60 minutes).
TOKEN_MINUTES = 55

# Which App a token is of, when it is not the fleet's (agentlib/ghspend.py,
# "GitHub spend by consumer"): a step that mints from another App writes the
# token's SHA-256 and the App's word to this file under RUNNER_TEMP
# (`tag_budget`), and every client made from that token in the job says it
# (`GitHub.budget`), so two Apps of the same limit are told apart. Never the
# token itself.
BUDGETS_FILE = "agent-github-budgets"
_BUDGET_WORD = re.compile(r"[a-z]{1,20}")


def tag_budget(token: str, word: str, environ=None) -> bool:
    """Note that `token` spends the App `word`'s allowance, for this job's
    clients. Never raises: a measurement."""
    import hashlib
    import os
    environ = os.environ if environ is None else environ
    temp = str(environ.get("RUNNER_TEMP") or "")
    if not temp or not token or not _BUDGET_WORD.fullmatch(word or ""):
        return False
    try:
        with open(os.path.join(temp, BUDGETS_FILE), "a", encoding="utf-8") as handle:
            handle.write(f"{hashlib.sha256(token.encode()).hexdigest()} {word}\n")
        return True
    except OSError:
        return False


def budget_of(token: str, environ=None) -> str:
    """The App word `tag_budget` noted for `token` in this job, or ''."""
    import hashlib
    import os
    environ = os.environ if environ is None else environ
    temp = str(environ.get("RUNNER_TEMP") or "")
    if not temp or not token:
        return ""
    try:
        with open(os.path.join(temp, BUDGETS_FILE), encoding="utf-8") as handle:
            lines = handle.read(64 * 1024).splitlines()
    except OSError:
        return ""
    digest = hashlib.sha256(token.encode()).hexdigest()
    for line in lines:
        found, _, word = line.partition(" ")
        if found == digest and _BUDGET_WORD.fullmatch(word):
            return word
    return ""


class OutOfTime(RateLimited):
    """The client's own deadline (`GitHub.deadline`) passed: this request and
    every one after it are refused unsent, as when the allowance runs out, so
    a Plan that ran long ends cleanly instead of being killed by its job's
    timeout (2026-12-12). `reset` is never: it does not come back."""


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


# A connection broken while it stood idle (GitHub closes kept-alive ones after a while): the read
# is asked again once on a new connection, as a request that was never answered.
_STALE = (http.client.RemoteDisconnected, http.client.CannotSendRequest, http.client.ResponseNotReady,
          ConnectionResetError, BrokenPipeError, ConnectionAbortedError)


class _Response(http.client.HTTPResponse):
    """An answer that knows whether it was read to its end: `early` when it
    was closed with its body still unread (the connection then carries the
    rest of it, and is never asked again)."""

    early = False

    def close(self):
        if self.fp is not None:
            self.early = True
        super().close()

    # A read that fails part way (a broken chunk: http.client drops the file and raises IncompleteRead)
    # leaves the rest of the body on the connection too: early, and the connection is never asked again.
    def read(self, amt=None):
        try:
            return super().read(amt)
        except BaseException:
            self.early = True
            raise

    def readinto(self, b):
        try:
            return super().readinto(b)
        except BaseException:
            self.early = True
            raise

    def read1(self, n=-1):
        try:
            return super().read1(n)
        except BaseException:
            self.early = True
            raise

    def readline(self, limit=-1):
        try:
            return super().readline(limit)
        except BaseException:
            self.early = True
            raise


class _HTTPS(http.client.HTTPSConnection):
    response_class = _Response


class _HTTP(http.client.HTTPConnection):
    response_class = _Response


class _KeepAlive(urllib.request.HTTPSHandler):
    """One client's reads over one kept-alive connection a host and a thread,
    and its one TLS context (2026-12-19 profile, ticket 4146: a Plan opened a
    new connection and TLS handshake for each of its 4,351 requests, and set
    up a new context for each). Only GET and HEAD, and never through a proxy
    (urllib's own handler tunnels those): a write keeps its own connection,
    as before, so a write is never sent twice. A connection is asked again
    only once the answer before it was read to its end; one closed early, or
    that the server said it closes, is dropped."""

    connection = _HTTPS
    plain_connection = _HTTP
    # Ahead of urllib's own HTTP handler (500), which build_opener still adds for plain http.
    handler_order = 499

    def __init__(self, context: ssl.SSLContext):
        super().__init__(context=context)
        self._context = context
        self._kept: dict = {}
        self._lock = threading.Lock()
        self.opened = 0

    def https_open(self, req):
        if req.get_method() not in ("GET", "HEAD") or getattr(req, "_tunnel_host", None):
            self.opened += 1
            return super().https_open(req)
        return self._pooled(req, lambda host, timeout: self.connection(host, timeout=timeout, context=self._context))

    def http_open(self, req):
        if req.get_method() not in ("GET", "HEAD") or getattr(req, "_tunnel_host", None) or req.host != urllib.parse.urlsplit(req.full_url).netloc:
            self.opened += 1
            return urllib.request.HTTPHandler().http_open(req)
        return self._pooled(req, lambda host, timeout: self.plain_connection(host, timeout=timeout))

    def _pooled(self, req, make):
        key = (req.type, req.host, threading.get_ident())
        headers = dict(req.unredirected_hdrs)
        headers.update({k: v for k, v in req.headers.items() if k not in headers})
        headers = {name.title(): value for name, value in headers.items()}
        for attempt in (0, 1):
            with self._lock:
                conn, before = self._kept.pop(key, (None, None))
            if conn is not None and (before is None or not before.isclosed() or before.early or before.will_close):
                conn.close()
                conn = None
            fresh = conn is None
            if fresh:
                conn = make(req.host, req.timeout)
                self.opened += 1
            else:
                conn.timeout = req.timeout
                if conn.sock is not None:
                    conn.sock.settimeout(req.timeout)
            try:
                conn.request(req.get_method(), req.selector, req.data, headers)
                response = conn.getresponse()
            except _STALE as error:
                conn.close()
                if fresh or attempt:
                    raise urllib.error.URLError(error) from None
                continue
            except OSError as error:
                conn.close()
                raise urllib.error.URLError(error) from None
            with self._lock:
                self._kept[key] = (conn, response)
            response.url = req.get_full_url()
            response.msg = response.reason
            return response
        raise urllib.error.URLError("no connection")  # never reached

    def close(self):
        with self._lock:
            kept, self._kept = list(self._kept.values()), {}
        for conn, _ in kept:
            conn.close()


# Who asked, for a call made ahead of the code (agentlib/readahead.py `AskAhead`), until the code takes its answer (`took`).
AHEAD_SITE = "asked ahead"


class _Kept(io.BytesIO):
    """An answer read whole: a kept one GitHub said had not changed, or a
    fresh one just kept. Read as a response is (`read`, `headers`)."""

    status = 200

    def __init__(self, body: bytes, link: str):
        super().__init__(body)
        self.headers = {"Link": link} if link else {}

    def __exit__(self, *exc):
        return False


# GitHub's own steps after a job's last step: "Post job cleanup.", then the
# stop of each service container with that container's whole log, then
# "Cleaning up orphan processes". A job with services (Postgres, Vault) has
# hundreds of such lines, so the end of its log was only them: on 2026-12-09
# the fix round of control#2146 (PR #2169) read 12,000 bytes of Vault's start-up
# log, never the one failing test above them, spent 3.3M tokens finding
# nothing, and its approved pull request was closed for a clean restart.
_POST_JOB = re.compile(rb"^(?:\S+Z )?(?:Post job cleanup\.|##\[group\]Stop containers|Stop and remove container: |Cleaning up orphan processes)",
                       re.MULTILINE)


def before_post_job(body: bytes) -> bytes:
    """A job log without GitHub's post-job lines (`_POST_JOB`): everything
    before the first of them, or the whole log when it has none or starts
    with one."""
    found = _POST_JOB.search(body)
    return body[:found.start()] if found and found.start() > 0 else body


# The most plain reads a client keeps in `asked_gets` (agentlib/readahead.py MAX_QUESTIONS).
_MOST_ASKED = 5000


class GitHub:
    # The longest a client made in this process waits in all for GitHub's
    # rate limit, in seconds, unless it is made with its own: each script
    # sets it for what it does (scripts/plan.py and act.py a few seconds, a
    # work run's start a few minutes, its publish and record up to 70
    # minutes; docs/how-it-works.md, "GitHub's rate limit"). 0: never wait.
    default_limit_wait = 0.0
    # Which repositories have left GitHub (agentlib/moved.py), read once by
    # the first request this process sends.
    moved = None
    # The calls' counts are kept under it (`_attempts`): Plan asks some reads a few at a time (agentlib/readahead.py).
    _count_lock = threading.Lock()
    # Of the questions asked at the same time that GitHub gives no answer to, one asks whether it is there (`_there`).
    _there_lock = threading.Lock()

    def __init__(self, token: str, api: str = "https://api.github.com", timeout: int = 30, limit_wait: float | None = None,
                 sleep=time.sleep, clock=time.time, leftovers: bool = False):
        if not token:
            raise ValueError("no GitHub token")
        # True: for reading what a repository that moved left behind here. Any other client is refused (agentlib/moved.py).
        self._leftovers = leftovers
        self._asking = threading.local()
        self._token = token
        # The App this token spends, when a step said it is not the fleet's (`tag_budget`); '' otherwise.
        self.budget = budget_of(token)
        self.api = api.rstrip("/")
        self.timeout = timeout
        # One TLS context and kept-alive reads for this client (`_KeepAlive`): one token, one pool.
        self._keepalive = _KeepAlive(ssl.create_default_context())
        self.limit_wait = float(GitHub.default_limit_wait if limit_wait is None else limit_wait)
        self._sleep, self._clock = sleep, clock
        # Seconds waited for the rate limit so far (the run record says them),
        # and the refusal that ran past `limit_wait`: until its reset, every
        # request is refused at once with it, unsent, so a step that has
        # run out stops quickly instead of asking again and again.
        self.limit_waited = 0.0
        self.exhausted: RateLimited | None = None
        # When this client stops asking (a `clock()` time), or None: past it,
        # every request is refused unsent with OutOfTime (scripts/plan.py sets
        # it, PLAN_HARD_SECONDS from Plan's start).
        self.deadline: float | None = None
        # For one round of the tick, once some repository has moved to the forge (`homes.by_home`). A read that got no connection or no
        # answer in any of its tries isn't asked again (`_hung`), and when GitHub then says nothing to a short question either
        # (`_there`), nothing more is asked, so the round goes on with the forge instead of waiting out each question. `silent`: that
        # first read, '' while GitHub answers. A refusal or an error of GitHub's is an answer.
        self.one_round = False
        self.silent = ""
        self._hung: set = set()
        self._answers = 0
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
        # Every window those headers named and still open: {resource: {reset: row}} (`_note_rate`).
        self._windows: dict[str, dict] = {}
        # Requests sent by what they asked for (`endpoint`: the path with
        # its owner, repository, numbers and commits taken out), for the
        # same line: which reads the calls went to.
        self.endpoint_calls: dict[str, int] = {}
        # The ones that counted against the allowance, by the repository they were about (`about`).
        self.repo_calls: dict[str, int] = {}
        # And by who asked (`call_site`: the first caller outside the client
        # and its wrappers), `<endpoint> <- <module>.<function>`: which code
        # the calls went to, for cutting them (2026-12-12). Never a decision.
        self.site_calls: dict[str, int] = {}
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

    @staticmethod
    def _homes():
        """What has left GitHub (`moved`). Read here, not where this file is loaded: the merge queue takes it from main with three
        others and nothing else (approvals.py `FILES`), and says beforehand that nothing has."""
        if GitHub.moved is None:
            from . import moved
            GitHub.moved = moved.Moved()
        return GitHub.moved

    def _stays(self, method, url, body) -> None:
        """Refuses, unsent, a request about a repository that moved to the lab forge."""
        if self._leftovers and method == "GET" or self._homes().none:
            return
        if url == f"{self.api}/graphql" and isinstance(body, dict) and body.get("query") in ((_EDITED, _TICKET_EDITS, _TICKET_TRUST) if self._leftovers else (_EDITED,)):
            return
        from .moved import Unsure
        at = urllib.parse.urlsplit(url)
        path = at.path
        base = urllib.parse.urlsplit(self.api).path.rstrip("/")
        asked = path[len(base):] if base and path.startswith(base + "/") else path
        if getattr(self._asking, "it", None) == (method, asked):
            return
        try:
            why = GitHub.moved.why(method, asked, body, at.query)
        except Unsure as one:
            if one.comment:
                GitHub.moved.of[one.comment] = self._issue_of(one.comment)
            elif not self._look(one.number):
                raise GitHubError(0, method, path, f"not asked: #{one.number} is no record of the engine's that this token can see") from None
            return self._stays(method, url, body)
        if why:
            raise GitHubError(0, method, path, f"not asked: {why}")

    def _issue_of(self, comment: int) -> int:
        """The issue a comment of the control repository is on."""
        moved = GitHub.moved
        said = str((self.request("GET", f"repos/{moved.org}/{moved.control}/issues/comments/{int(comment)}") or {}).get("issue_url") or "")
        number = said.rsplit("/", 1)[-1]
        if not said.lower().endswith(f"/repos/{moved.org}/{moved.control}/issues/{number}") or not number.isdigit():
            raise GitHubError(0, "GET", f"comment {int(comment)}", "GitHub doesn't say which issue it is on")
        return int(number)

    def _look(self, number: int) -> bool:
        """Asks GitHub once whether an issue of the control repository is one of the engine's records. What this token isn't shown is
        none, for this call: another client's token may see it."""
        moved = GitHub.moved
        path = f"repos/{moved.org}/{moved.control}/issues/{int(number)}"
        self._asking.it = ("GET", "/" + path)
        try:
            moved.learn(self.request("GET", path))
        except GitHubError as error:
            if error.status not in (404, 410):
                raise
            return False
        finally:
            self._asking.it = None
        return number in moved.known

    def is_record(self, number: int) -> bool:
        """Is this issue of the control repository one of the engine's records? Asked of GitHub once, where no list has said."""
        moved = self._homes()
        return (number in moved.known or self._look(number)) and moved.known[number]

    def _noted(self, url: str, found):
        """Keeps what an answer says of the control repository's issues (agentlib/moved.py `learn`), and gives the answer: without the
        tickets' old copies, but to a client that is there to read those."""
        moved = GitHub.moved
        if moved is not None and not moved.none and moved.control and re.search(rf"/repos/{re.escape(moved.org)}/{re.escape(moved.control)}/issues(?:/[0-9]+)?(?:[?]|\Z)", url, re.I):
            learnt = moved.learn(found)
            return found if self._leftovers else learnt
        return found

    def _read_whole(self, url: str) -> tuple:
        """A plain read of `url` through the whole path below (the kept ETags, a 304,
        the runs listing), read whole: (body, link). For asking ahead (agentlib/readahead.py)."""
        with self._open("GET", url) as response:
            return response.read(), response.headers.get("Link") or ""

    def _took(self, url: str) -> None:
        """The code took an answer asked ahead: the call counts as asked from where the code asks."""
        kind = endpoint(urllib.parse.urlsplit(url).path)
        with self._count_lock:
            if self.site_calls.get(f"{kind} <- {AHEAD_SITE}"):
                self.site_calls[f"{kind} <- {AHEAD_SITE}"] -= 1
                site = f"{kind} <- {call_site()}"
                self.site_calls[site] = self.site_calls.get(site, 0) + 1

    def _open(self, method, url, body=None, accept=None, follow=True):
        ahead = getattr(self, "ahead", None)
        beside = ahead is not None and getattr(ahead.worker, "on", False)
        if method == "GET" and accept is None and follow and body is None:
            # The plain reads this round asks, in its order, for the next one to ask ahead
            # (agentlib/readahead.py `AskAhead`); and what this one asked ahead, taken once.
            if not beside:
                asked = self.__dict__.setdefault("asked_gets", [])
                if len(asked) < _MOST_ASKED:
                    asked.append(url)
                if ahead is not None:
                    found = ahead.take(url)
                    if found is not None:
                        return _Kept(*found)
        self._stays(method, url, body)
        if ahead is not None and method not in ("GET", "HEAD") and not url.endswith("/graphql"):
            ahead.wrote()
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
        opener = urllib.request.build_opener(self._keepalive) if follow else urllib.request.build_opener(_NoRedirect, self._keepalive)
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
            if not beside:                  # the code did not wait for it here (AskAhead.take counts what it did)
                self.wait_seconds += time.monotonic() - started

    def _graphql(self, name: str, body: dict):
        """One GraphQL query, counted under the method that asked it
        (`graphql:<name>` in `endpoint_calls`), so a step's GitHub calls line
        and the Plan cost ledger say which query spent them."""
        _naming.name = name                 # of this thread's query: several are asked at once (`who_wrote_many`)
        try:
            return self.request("POST", "graphql", body=body)
        finally:
            _naming.name = ""

    def _attempts(self, opener, request, method, path, graphql, follow, conditional=None):
        last = None
        named = getattr(_naming, "name", "")
        kind = (f"graphql:{named}" if named else "graphql") if graphql else endpoint(path)
        if self.deadline is not None and not isinstance(self.exhausted, OutOfTime) and self._clock() >= self.deadline:
            self.exhausted = OutOfTime(0, method, path, "Plan's own deadline passed", float("inf"))
        if self.exhausted is not None:
            if self._clock() < self.exhausted.reset:
                raise self.exhausted
            self.exhausted = None
        if self.silent:
            raise GitHubError(0, method, path, f"not asked: GitHub gave no answer to {self.silent} this round")
        if (path, kind) in self._hung:
            raise GitHubError(0, method, path, "not asked: GitHub gave no answer to this question before in this round")
        attempt = waits = unheard = 0
        answers = self._answers
        repo = about(path, request.data if graphql else None)
        while attempt < 4:
            ahead = getattr(self, "ahead", None)
            beside = ahead is not None and getattr(ahead.worker, "on", False)
            site = f"{kind} <- {AHEAD_SITE if beside else call_site()}"
            # Under a lock: Plan asks some reads a few at a time (agentlib/readahead.py), and the cost line counts each once.
            with self._count_lock:
                self.calls += 1
                self.repo_calls[repo] = self.repo_calls.get(repo, 0) + 1
                self.endpoint_calls[kind] = self.endpoint_calls.get(kind, 0) + 1
                self.site_calls[site] = self.site_calls.get(site, 0) + 1
                if graphql:
                    self.graphql_calls += 1
                if beside:
                    ahead.worker.calls += 1
            try:
                response = opener.open(request, timeout=self.timeout)
                self._answers += 1
                self._note_rate(getattr(response, "headers", None), graphql)
                return response
            except urllib.error.HTTPError as error:
                self._answers += 1
                self._note_rate(error.headers, graphql)
                if error.code == 304 and conditional:
                    # Not modified: the kept answer, byte for byte.
                    error.close()
                    self.not_modified += 1
                    self.repo_calls[repo] -= 1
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
                if wait is None and error.code in (403, 429) and _LIMIT_WORDS.search(detail):
                    wait = UNSAID_LIMIT_SECONDS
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
                unheard += 1
                if method not in ("GET", "HEAD") or self.silent:        # given up on meanwhile, by a question asked beside this one
                    raise last from None
            time.sleep(1 + attempt * 2)
            attempt += 1
        if self.one_round and unheard == attempt and self._answers == answers:         # nor did another thread's question get one meanwhile
            self._hung.add((path, kind))
            with self._there_lock:
                if not self.silent and self._answers == answers and not self._there():
                    self.silent = f"{method} {endpoint(path)} ({last.message}, {attempt} tries)"
                    print(f"::warning::GitHub gave no answer to {self.silent}: it is not asked again this round, and what lives there is unread.", flush=True)
        raise last

    def _there(self) -> bool:
        """Does GitHub answer at all? Its shortest question, which it doesn't count, once and past every retry. Yes too when there is no time left to ask."""
        left = THERE_SECONDS if self.deadline is None else min(THERE_SECONDS, self.deadline - self._clock())
        if left <= 0:
            return True
        with self._count_lock:
            self.calls += 1
            self.endpoint_calls["rate_limit"] = self.endpoint_calls.get("rate_limit", 0) + 1
        request = urllib.request.Request(f"{self.api}/rate_limit", headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self._token}", "User-Agent": "agents-control"})
        try:
            urllib.request.build_opener(_NoRedirect).open(request, timeout=left).close()        # on a connection of its own
        except urllib.error.HTTPError as error:         # a refusal or a server error is an answer
            error.close()
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            return False
        self._answers += 1                              # those that wait to ask the same have their answer
        return True

    def close(self) -> None:
        """Close this client's kept-alive connections (`_KeepAlive`); it can still ask after, on new ones."""
        keepalive = getattr(self, "_keepalive", None)
        if keepalive is not None:
            keepalive.close()

    def __enter__(self) -> "GitHub":
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    def __del__(self):
        try:
            self.close()
        except Exception:  # noqa: BLE001 - never an error at the end
            pass
        # What it spent, for the job's line at the end (`SPENT`); never an error.
        try:
            if getattr(self, "calls", 0):
                SPENT.append(types.SimpleNamespace(calls=self.calls, not_modified=self.not_modified, rate=dict(self.rate), budget=getattr(self, "budget", ""),
                                                   endpoint_calls=dict(self.endpoint_calls), repo_calls=dict(self.repo_calls)))
        except Exception:  # noqa: BLE001 - a measurement
            pass

    def waited_words(self) -> str:
        """`waited N minutes for GitHub's allowance`, or '' when it never waited."""
        return waited_words(self.limit_waited)

    def _note_rate(self, headers, graphql: bool) -> None:
        """Keep the allowance an answer's `x-ratelimit-*` headers state: the
        lowest of the windows still open. GitHub counts one token's requests
        in two windows under the same name, `core`: pull requests, labels and
        compares in one; comments, contents, checks and Actions in the other
        (seen 2026-12-17: 4,665 left and 1,308 left, a second apart; `GET
        /rate_limit` states the fuller one). Until then the last answer stood:
        a Plan that ended on a pull request said 5,605 left while the other
        window ran to 0 and seven of the nine runs it started failed."""
        try:
            remaining, limit, reset = (headers.get(f"x-ratelimit-{name}") for name in ("remaining", "limit", "reset"))
            resource = str(headers.get("x-ratelimit-resource") or ("graphql" if graphql else "core"))
        except AttributeError:
            return
        try:
            row = {"remaining": int(remaining), "limit": int(limit), "reset": int(reset)}
        except (TypeError, ValueError):
            return
        with self._count_lock:              # answers to questions asked ahead come on other threads
            held = self._windows.setdefault(resource[:40], {})
            held[row["reset"]] = row
            for ended in [at for at in held if at <= time.time() and at != row["reset"]]:
                del held[ended]
            self.rate[resource[:40]] = min(held.values(), key=lambda window: window["remaining"])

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
        url = self._url(path, params)
        with self._open(method, url, body=body) as response:
            raw = response.read()
        found = json.loads(raw) if raw else None
        return self._noted(url, found)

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
            page = self._noted(url, page)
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
        """Every repository the token can see in the org, or on the account.

        An App installation token (`ghs_...`) asks for the installation's own
        list, which is exactly what it can reach; any other token (a person's,
        in a dry run) lists the organisation. `org` may also be a person's own
        account (the personal space's control repository lives on its owner's
        account, not in an organisation): GitHub answers 404 for it as an
        organisation, and its repositories are the ones that token's person
        owns there, else the account's public ones.
        """
        owned = lambda repos: [r for r in repos if (r.get("owner") or {}).get("login", "").lower() == org.lower()]  # noqa: E731
        if self._token.startswith("ghs_"):
            try:
                return owned(self.paginate("installation/repositories", key="repositories"))
            except GitHubError as error:
                if error.status not in (401, 403, 404):
                    raise
        try:
            return self.paginate(f"orgs/{org}/repos", {"type": "all"})
        except GitHubError as error:
            if error.status != 404:
                raise
        try:
            mine = owned(self.paginate("user/repos", {"affiliation": "owner", "visibility": "all"}))
        except GitHubError as error:
            if error.status not in (401, 403, 404):
                raise
            mine = []
        return mine or self.paginate(f"users/{org}/repos", {"type": "owner"})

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

    def items_since(self, owner: str, repo: str, since: str) -> list[dict]:
        """Issues and pull requests, open and closed, updated since `since`,
        the most recently updated first: one page of 100 at most (the
        incremental Plan's since-list, agentlib/incremental.py)."""
        return self.get(f"repos/{owner}/{repo}/issues", state="all", since=since, sort="updated", direction="desc", per_page=100) or []

    def closed_items(self, owner: str, repo: str, since: str, pulls: bool = True, issue_bodies: int = 0) -> list[dict]:
        """Every issue and pull request that is closed and was updated since
        `since`, the last changed first, shaped as REST's list has them; a
        pull request with its body and branch (`head`), an issue with its
        body only among the newest `issue_bodies` (else None: bodies are nine
        tenths of the answer). Without `pulls` the issues alone, each with its
        title, labels, times and how it ended, and nothing of who. All of
        them or a GitHubError. Until 2026-12-24 this was the newest 300: one
        day of the 14 its readers count in a busy repository."""
        found = self._closed_list(owner, repo, "issues", since, issue_bodies, _CLOSED_ITEM if pulls else _CLOSED_TITLE)
        if pulls:
            found += self._closed_list(owner, repo, "pullRequests", since, 0, _CLOSED_ITEM)
        # Changed while the list was read, one is given twice: its newer self.
        newest: dict = {}
        for item in sorted(found, key=lambda item: item["updated_at"], reverse=True):
            newest.setdefault(item["number"], item)
        return list(newest.values())

    def _closed_list(self, owner: str, repo: str, kind: str, since: str, bodies: int, fields: str) -> list[dict]:
        issues, out, after = kind == "issues", [], None
        for _page in range(CLOSED_PAGES):
            # GitHub filters issues by `since`; pull requests come newest first, and the reading stops at an older one.
            which = "states:CLOSED,filterBy:{since:$since}" if issues else "states:[CLOSED,MERGED]"
            asked = fields + (" stateReason" + (" body" if len(out) < bodies else "") if issues else " isDraft mergedAt headRefName body")
            query = ("query($owner:String!,$name:String!,$after:String" + (",$since:DateTime!" if issues else "") + "){repository(owner:$owner,name:$name){"
                     f"{kind}({which},first:100,after:$after,orderBy:{{field:UPDATED_AT,direction:DESC}})"
                     f"{{pageInfo{{hasNextPage endCursor}} nodes{{{asked}}}}}}}}}")
            data = self._graphql("closed_items", {"query": query, "variables": {"owner": owner, "name": repo, "after": after, **({"since": since} if issues else {})}})
            try:
                if data.get("errors"):
                    raise ValueError
                listed = data["data"]["repository"][kind]
                rows = [_closed_item(node, issues) for node in listed["nodes"]]
                more, after = listed["pageInfo"]["hasNextPage"], listed["pageInfo"]["endCursor"]
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise GitHubError(0, "POST", "graphql", f"the closed {'issues' if issues else 'pull requests'} of {repo} could not be read") from error
            out += [row for row in rows if row["updated_at"] >= since]
            if not more or (rows and rows[-1]["updated_at"] < since):
                return out
        raise GitHubError(0, "POST", "graphql", f"more than {CLOSED_PAGES * 100} closed items in {repo}")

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
        """The latest 30 workflow runs on a branch, newest first, and after them, for each workflow whose newest
        push or scheduled result is a failure, the newest and the first one of each kind since it last passed, where
        they are not among the 30: on a busy branch 30 runs are twenty minutes (this engine's own main, 2026-12-17),
        so a suite red since this morning was not among them, nor was since when. The failures and the passes
        are asked for by what they are: a workflow that also follows another one has a skipped run for each of
        that one's, and they lay over the failure of one weekly publish (2026-12-21). Of each kind of failure
        the newest 1,000 are read, all GitHub gives. A workflow that is gone has none."""
        def some(path: str, **query) -> list[dict]:
            return (self.get(f"repos/{owner}/{repo}/actions/{path}", branch=branch, **query) or {}).get("workflow_runs", [])

        def when(run: dict) -> tuple:
            return run.get("created_at") or "", run.get("id") or 0

        bad = ("failure", "timed_out", "startup_failure")
        runs = some("runs", per_page=30)
        results: dict = {}
        for run in runs:
            if run.get("status") == "completed" and run.get("event") in ("push", "schedule") and run.get("conclusion") in ("success", *bad):
                results.setdefault(run.get("workflow_id"), {})[run.get("id")] = run
        for event in ("push", "schedule"):
            for status in bad:
                for page in range(1, 11):
                    found = some("runs", event=event, status=status, per_page=100, page=page)
                    for run in found:
                        results.setdefault(run.get("workflow_id"), {})[run.get("id")] = run
                    if len(found) < 100:
                        break
        listed, older = {run.get("id") for run in runs}, []
        for which, mine in results.items():
            rows = sorted(mine.values(), key=when, reverse=True)
            if not which or rows[0].get("conclusion") == "success":
                continue
            own = ("push", "schedule", "workflow_dispatch")
            try:
                # One call as a rule: a pass after another workflow's run counts for nothing, and only a page
                # full of those needs the kinds asked for one by one.
                page = some(f"workflows/{which}/runs", status="success", per_page=100)
                passes = [r for r in page if r.get("event") in own]
                if not passes and len(page) == 100:
                    passes = [r for event in own for r in some(f"workflows/{which}/runs", event=event, status="success", per_page=1)]
            except GitHubError as error:
                if error.status == 404:
                    continue
                raise               # not known: with no pass, an old failure would look new
            passed = max(map(when, passes), default=("", 0))
            for event in ("push", "schedule"):
                row = [r for r in rows if r.get("event") == event and r.get("conclusion") != "success" and when(r) > passed]
                older += [r for place, r in enumerate(row) if place in (0, len(row) - 1) and r.get("id") not in listed]
        return runs + sorted(older, key=when, reverse=True)

    def workflow_run(self, owner: str, repo: str, run_id: int) -> dict | None:
        """One workflow run, or None if there is no such run. A completed run
        the session store keeps (KEPT_RUNS, seeded from the ledgers' file:
        agentlib/ledgerread.py `use_runs`) is answered from there, without a
        call, once it is KEPT_SETTLED_HOURS old (a completed attempt never
        changes, a younger run may be re-run). KEPT_COUNTS also counts the
        runs asked that were younger than that (`young`): what the settle
        window costs. A run of the forge's own (FORGE_RUNS) is never asked of
        GitHub."""
        forge = FORGE_RUNS.get((str(repo).lower(), int(run_id)))
        if forge is not None:
            return forge
        kept = KEPT_RUNS.get((str(repo).lower(), int(run_id)))
        if kept is not None and _settled(kept):
            KEPT_COUNTS["kept"] += 1
            return dict(kept)
        KEPT_COUNTS["asked"] += 1
        try:
            found = self.get(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}")
            if isinstance(found, dict) and not _settled(found):
                KEPT_COUNTS["young"] += 1
            elif isinstance(found, dict) and found.get("status") == "completed" and kept is None and KEPT_RUNS:
                NOT_KEPT[int(run_id)] = found
            return found
        except GitHubError as error:
            if error.status == 404:
                return None
            raise

    def refresh_workflow_run(self, owner: str, repo: str, run_id: int) -> dict | None:
        key = (owner.lower(), repo.lower(), int(run_id))
        if key[1:] in FORGE_RUNS:
            return FORGE_RUNS[key[1:]]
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
        data = self._graphql("issue_edits", {"query": _TICKET_EDITS, "variables": {"owner": owner, "name": repo, "number": int(number)}})
        if not isinstance(data, dict) or data.get("errors"):
            raise GitHubError(0, "POST", "graphql", "the edit history could not be read")
        try:
            return _edits_of(data["data"]["repository"]["issue"])
        except ValueError as error:
            raise GitHubError(0, "POST", "graphql", "the edit history is longer than could be read") from error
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
        {repo: the same list `closed_issues` gives}. The same query per
        repository, asked once for many. A repository left out of the answer
        (GitHub refused its query, whole or for that one) is one the caller
        asks `closed_issues` for: asked together they can be too much where
        each by itself is not."""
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
                if f"r{n}" in failed:
                    continue
                try:
                    out[name] = _closed_issues(data["data"][f"r{n}"], name)
                except (KeyError, TypeError, ValueError):
                    continue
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
        failure = GitHubError(0, "POST", "graphql", "who wrote the issue and its comments could not be read")
        out = {"author": "", "editors": [], "comments": []}
        after = None
        for _page in range(10):
            data = self._graphql("issue_trust", {"query": _TICKET_TRUST, "variables": {"owner": owner, "name": repo, "number": int(number), "after": after}})
            if not isinstance(data, dict) or data.get("errors"):
                raise failure
            try:
                issue = data["data"]["repository"]["issue"]
                edits = issue["userContentEdits"]
                if edits["totalCount"] > len(edits["nodes"]):
                    raise failure
                out["author"] = (issue.get("author") or {}).get("login") or ""
                out["editors"] = [(node.get("editor") or {}).get("login") or "" for node in edits["nodes"]]
                out["comments"] += _trust_comments(issue["comments"]["nodes"])
                page = issue["comments"]["pageInfo"]
                if not page["hasNextPage"]:
                    return out
                after = page["endCursor"]
            except (KeyError, TypeError, ValueError) as error:
                raise failure from error
        raise failure  # more comments than this reads: refuse rather than guess

    def who_wrote_many(self, owner: str, repo: str, tickets: dict) -> dict:
        """`issue_trust` and `issue_edits` for many tickets of one repository, a few queries at once. `tickets`: {number: with its
        comments}; without them only `issue_edits` is answered. {number: {title, body, updated_at, issue_edits, issue_trust}}, with the
        text those answers are about. A ticket GitHub didn't answer whole is left out (`parse_who_wrote`), and so is every one of a
        query it refused: the caller asks for each alone, and never takes one that is missing for one that nobody edited."""
        parts = []
        for with_comments, size in ((True, WHO_BATCH), (False, EDITS_BATCH)):
            some = sorted({int(n) for n, comments in tickets.items() if bool(comments) is with_comments})
            parts += [(with_comments, some[i:i + size]) for i in range(0, len(some), size)]
        if not parts:
            return {}

        def ask(part) -> dict:
            with_comments, numbers = part
            what = "number title body updatedAt lastEditedAt author{login} " + _EDITS + (_WHO_COMMENTS if with_comments else "")
            fields = " ".join(f"i{n}:issue(number:{n}){{{what}}}" for n in numbers)
            query = f"query($owner:String!,$name:String!){{repository(owner:$owner,name:$name){{{fields}}}}}"
            try:
                return parse_who_wrote(self._graphql("who_wrote_many", {"query": query, "variables": {"owner": owner, "name": repo}}), numbers)
            except GitHubError:
                return {}

        waited, began, out = self.wait_seconds, time.monotonic(), {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=WHO_AT_ONCE, thread_name_prefix="who-wrote") as pool:
            for found in pool.map(ask, parts):
                out.update(found)
        self.wait_seconds = waited + time.monotonic() - began          # the code waited once for those asked together
        return out

    def issue_reads(self, owner: str, repo: str, numbers: list, branches: list) -> dict:
        """The label and title events of several issues or pull requests and
        the pull requests from several branches, ISSUE_BATCH to a query:
        `parse_issue_reads`. What a query could not answer whole is left
        out, and a query GitHub refuses leaves everything of it out: the
        caller reads those with `issue_events` and `pulls_for_branch`. A
        query answered with EVENTS_MOST events or more may be cut, and
        nothing says where: none of its events is used, and its items are
        asked again in two halves."""
        out = {"events": {}, "pulls": {}}
        numbers, branches = list(dict.fromkeys(int(n) for n in numbers)), list(dict.fromkeys(branches))
        wanted = [("e", n) for n in numbers] + [("b", b) for b in branches]
        parts = collections.deque(wanted[start:start + ISSUE_BATCH] for start in range(0, len(wanted), ISSUE_BATCH))
        while parts:
            part = parts.popleft()
            some = [n for kind, n in part if kind == "e"]
            names = [b for kind, b in part if kind == "b"]
            variables = {"owner": owner, "name": repo, **{f"b{i}": b for i, b in enumerate(names)}}
            try:
                data = self._graphql("issue_reads", {"query": issue_reads_query(some, names), "variables": variables})
            except GitHubError:
                continue
            found = parse_issue_reads(data, owner, some, names)
            out["pulls"].update(found["pulls"])
            if len(some) > 1 and _events_given(data, some) >= EVENTS_MOST:
                half = [("e", n) for n in some]
                parts.extend((half[:len(half) // 2], half[len(half) // 2:]))
                continue
            out["events"].update(found["events"])
        return out

    def close_pull(self, owner: str, repo: str, number: int):
        self.request("PATCH", f"repos/{owner}/{repo}/pulls/{int(number)}", body={"state": "closed"})

    def runs_for_sha(self, owner: str, repo: str, sha: str) -> list[dict]:
        """Every Actions workflow run for a commit (the first 100)."""
        page = self.get(f"repos/{owner}/{repo}/actions/runs", head_sha=sha, per_page=100)
        return (page or {}).get("workflow_runs", [])

    def run_jobs(self, owner: str, repo: str, run_id: int) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}/jobs", {"filter": "latest"}, key="jobs", max_pages=2)

    def cancel_run(self, owner: str, repo: str, run_id: int) -> None:
        self.request("POST", f"repos/{owner}/{repo}/actions/runs/{int(run_id)}/cancel")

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
                out = self._noted(f"/repos/{owner}/{repo}/issues", out)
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

    def runs_in_job(self, node_ids: list[str], job: str) -> set:
        """Those of these workflow runs (`node_id`) whose job named `job` is in progress now, from GitHub's check runs:
        one GraphQL query for up to 50 runs, never one call a run. Raises GitHubError when an answer can't be read."""
        going, wanted = set(), [n for n in dict.fromkeys(node_ids) if isinstance(n, str) and n]
        try:
            for start in range(0, len(wanted), 50):
                ids = wanted[start:start + 50]
                data = self._graphql("runs_in_job", {"query": _IN_JOB, "variables": {"ids": ids, "name": job}})
                if not isinstance(data, dict) or data.get("errors"):
                    raise TypeError
                for node in data["data"]["nodes"]:
                    if isinstance(node, dict) and ((node.get("checkSuite") or {}).get("checkRuns") or {}).get("totalCount"):
                        going.add(node["id"])
        except (KeyError, TypeError) as error:
            raise GitHubError(0, "POST", "graphql", f"the runs' jobs could not be read ({type(error).__name__})") from None
        return going

    def edited_comments(self, node_ids: list[str]) -> set:
        """Those of these comments (`node_id`) that were ever edited. REST
        says only `updated_at`, in whole seconds: an edit in the second a
        comment was made does not show there. Raises GitHubError when one of
        them cannot be read."""
        edited, wanted = set(), list(dict.fromkeys(node_ids))
        try:
            for start in range(0, len(wanted), 100):
                ids = wanted[start:start + 100]
                data = self._graphql("edited_comments", {"query": _EDITED, "variables": {"ids": ids}})
                if not isinstance(data, dict) or data.get("errors"):
                    raise TypeError
                nodes = data["data"]["nodes"]
                if [node["id"] for node in nodes] != ids or any(node["__typename"] != "IssueComment" for node in nodes):
                    raise TypeError
                edited |= {node["id"] for node in nodes if node["lastEditedAt"] is not None}
        except (AttributeError, KeyError, TypeError) as error:
            raise GitHubError(0, "POST", "graphql", "whether the comments were edited could not be read") from error
        return edited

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

    def closing_pulls(self, owner: str, repo: str, number: int) -> list[dict]:
        """The pull requests that close an issue, open, closed or merged:
        those that say so with a closing keyword or are linked to it
        (GraphQL `closedByPullRequestsReferences`, one query, at most 10),
        each {number, state: open|closed|merged, merged_at, author, head,
        repo}. Raises GitHubError when it cannot be read."""
        query = ("query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issue(number:$n){"
                 "closedByPullRequestsReferences(first:10,includeClosedPrs:true){nodes{number state mergedAt headRefName "
                 "author{__typename login} repository{nameWithOwner}}}}}}")
        data = self._graphql("closing_pulls", {"query": query, "variables": {"owner": owner, "name": repo, "n": int(number)}})
        try:
            if not isinstance(data, dict) or data.get("errors"):
                raise TypeError
            nodes = data["data"]["repository"]["issue"]["closedByPullRequestsReferences"]["nodes"]
            return [{"number": int(node["number"]), "state": str(node["state"]).lower(), "merged_at": node.get("mergedAt"),
                     "author": rest_login(node.get("author")) or "", "head": str(node.get("headRefName") or ""),
                     "repo": str((node.get("repository") or {}).get("nameWithOwner") or "")} for node in nodes if isinstance(node, dict)]
        except (KeyError, TypeError, ValueError) as error:
            raise GitHubError(0, "POST", "graphql", "the pull requests that close the issue could not be read") from error

    def issue_events(self, owner: str, repo: str, number: int) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/issues/{int(number)}/events")

    def issue_history(self, owner: str, repo: str, number: int) -> list[dict]:
        """Every event of an issue, its closes too, always from GitHub: the
        tick's batched `issue_events` (agentlib/batchreads.py) holds label
        events alone. For what must not miss one (agentlib/grants.py `carry`)."""
        return self.paginate(f"repos/{owner}/{repo}/issues/{int(number)}/events")

    def repo_comments(self, owner: str, repo: str, since: str) -> list[dict]:
        """A repository's issue comments updated since `since`, oldest change
        first, the OLDEST 300 at most: a full answer has more behind it, to
        be read on from its last (plan.py `comment_changes`)."""
        return self.paginate(f"repos/{owner}/{repo}/issues/comments", {"since": since, "sort": "updated", "direction": "asc"}, max_pages=3)

    def comments(self, owner: str, repo: str, number: int, since: str | None = None) -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/issues/{int(number)}/comments", {"since": since})

    def pull(self, owner: str, repo: str, number: int) -> dict:
        return self.get(f"repos/{owner}/{repo}/pulls/{int(number)}")

    def state_list(self, owner: str, repo: str, label: str) -> list[dict]:
        """The control repository's state issues as the REST list has them,
        open and closed (agentlib/runtime.py `state_issues`): its own name,
        so a Plan reads it once (agentlib/readonce.py ONCE_READS)."""
        return self.issues(owner, repo, labels=label, state="all")

    def pulls_for_branch(self, owner: str, repo: str, branch: str, state: str = "all") -> list[dict]:
        return self.paginate(f"repos/{owner}/{repo}/pulls", {"state": state, "head": f"{owner}:{branch}"})

    def pull_conflicts(self, owner: str, repo: str) -> dict:
        """{number: CONFLICTING, MERGEABLE or UNKNOWN} for every open pull
        request, 100 to a query. UNKNOWN: GitHub works it out only once it is
        asked, so ask again a moment later."""
        query = ("query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){"
                 "pullRequests(states:OPEN,first:100,after:$after){nodes{number mergeable} pageInfo{hasNextPage endCursor}}}}")
        out, after = {}, None
        for _page in range(10):
            data = self._graphql("pull_conflicts", {"query": query, "variables": {"owner": owner, "name": repo, "after": after}})
            try:
                if data.get("errors"):
                    raise ValueError
                found = data["data"]["repository"]["pullRequests"]
                out.update({int(node["number"]): str(node["mergeable"]) for node in found["nodes"]})
                if not found["pageInfo"]["hasNextPage"]:
                    return out
                after = found["pageInfo"]["endCursor"]
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise GitHubError(0, "POST", "graphql", "which pull requests conflict could not be read") from error
        return out

    def behind_many(self, owner: str, repo: str, pairs: list) -> dict:
        """{(base, head): how many commits the branch `base` has that the
        commit `head` lacks} for (base, head) pairs, BEHIND_BATCH to a query.
        A pair GitHub could not compare is left out."""
        out: dict = {}
        wanted = list(dict.fromkeys(pairs))
        for start in range(0, len(wanted), BEHIND_BATCH):
            part = wanted[start:start + BEHIND_BATCH]
            heads = ",".join(f"$b{n}:String!,$h{n}:String!" for n in range(len(part)))
            fields = " ".join(f"c{n}:ref(qualifiedName:$b{n}){{compare(headRef:$h{n}){{behindBy}}}}" for n in range(len(part)))
            variables = {"owner": owner, "name": repo}
            for n, (base, head) in enumerate(part):
                variables.update({f"b{n}": f"refs/heads/{base}", f"h{n}": head})
            data = self._graphql("behind_many", {"query": f"query($owner:String!,$name:String!,{heads}){{repository(owner:$owner,name:$name){{{fields}}}}}",
                                                 "variables": variables})
            found = ((data or {}).get("data") or {}).get("repository") if isinstance(data, dict) else None
            if not isinstance(found, dict):
                raise GitHubError(0, "POST", "graphql", "how far behind their bases the pull requests are could not be read")
            for n, pair in enumerate(part):
                value = ((found.get(f"c{n}") or {}).get("compare") or {}).get("behindBy")
                if isinstance(value, int) and value >= 0:
                    out[pair] = value
        return out

    def files_many(self, owner: str, repo: str, ref: str, paths: list) -> dict:
        """{path: its text at `ref`} for several files of a repository,
        FILES_BATCH to a query. A path with no text file is left out; a file
        GitHub cut short fails the read."""
        out: dict = {}
        wanted = list(dict.fromkeys(paths))
        for start in range(0, len(wanted), FILES_BATCH):
            part = wanted[start:start + FILES_BATCH]
            heads = ",".join(f"$f{n}:String!" for n in range(len(part)))
            fields = " ".join(f"f{n}:object(expression:$f{n}){{... on Blob{{text isTruncated}}}}" for n in range(len(part)))
            data = self._graphql("files_many", {"query": f"query($owner:String!,$name:String!,{heads}){{repository(owner:$owner,name:$name){{{fields}}}}}",
                                                "variables": {"owner": owner, "name": repo, **{f"f{n}": f"{ref}:{path}" for n, path in enumerate(part)}}})
            found = ((data or {}).get("data") or {}).get("repository") if isinstance(data, dict) and not data.get("errors") else None
            if not isinstance(found, dict) or any((found.get(f"f{n}") or {}).get("isTruncated") for n in range(len(part))):
                raise GitHubError(0, "POST", "graphql", f"{len(part)} files of {repo} could not be read")
            for n, path in enumerate(part):
                text = (found.get(f"f{n}") or {}).get("text")
                if isinstance(text, str):
                    out[path] = text
        return out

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

    def skipped_required(self, owner: str, repo: str, branch: str, checks: list[dict]) -> list[str]:
        """None: a required check that was skipped is a passed one to GitHub. The lab forge's merge lane says otherwise (forgechecks.py)."""
        return []

    def statuses(self, owner: str, repo: str, sha: str) -> list[dict]:
        """The latest commit status per context."""
        return self.paginate(f"repos/{owner}/{repo}/commits/{sha}/status", key="statuses")

    def commit_statuses(self, owner: str, repo: str, sha: str) -> list[dict]:
        """Every commit status of `sha`, newest first, each with its `creator`
        (the combined status leaves that out): one page."""
        return self.paginate(f"repos/{owner}/{repo}/commits/{sha}/statuses", max_pages=1)

    def path_changed_since(self, owner: str, repo: str, path: str, since: str) -> bool:
        """Did any commit on the default branch touch `path` since `since`?"""
        # `get(path, **params)` takes the URL as `path`, so the query's own `path` goes in a dict.
        return bool(self.request("GET", f"repos/{owner}/{repo}/commits", {"path": path, "since": since, "per_page": "1"}))

    def commits_touching(self, owner: str, repo: str, path: str, most: int = 1) -> list[dict]:
        """The default branch's newest `most` commits that touch `path`, newest first."""
        return list(self.request("GET", f"repos/{owner}/{repo}/commits", {"path": path, "per_page": str(most)}) or [])

    def commits_since(self, owner: str, repo: str, since: str, most: int = 10) -> list[dict]:
        """The default branch's commits since `since` (ISO 8601), newest first, at most `most`."""
        return list(self.request("GET", f"repos/{owner}/{repo}/commits", {"since": since, "per_page": str(most)}) or [])

    def commit(self, owner: str, repo: str, sha: str) -> dict:
        return self.get(f"repos/{owner}/{repo}/commits/{sha}")

    def workflow_runs(self, owner: str, repo: str, workflow: str | None = None, created: str | None = None) -> list[dict]:
        """The latest 100 runs, newest first (one page on purpose)."""
        path = f"repos/{owner}/{repo}/actions/runs"
        if workflow:
            path = f"repos/{owner}/{repo}/actions/workflows/{workflow}/runs"
        page = self.get(path, per_page=100, created=created)
        return (page or {}).get("workflow_runs", [])

    def unfinished_runs(self, owner: str, repo: str, workflow: str) -> list[dict]:
        """Every run of one workflow file that has not finished, however old
        (`workflow_runs` is the newest 100, finished ones included). GitHub
        filters by one status a call; a run can move between two of them, so
        it may come twice."""
        path = f"repos/{owner}/{repo}/actions/workflows/{workflow}/runs"
        return [run for status in ("queued", "in_progress", "pending") for run in self.paginate(path, {"status": status}, key="workflow_runs", max_pages=3)]

    def workflow_runs_since(self, owner: str, repo: str, workflow: str, since: str, max_pages: int = 10) -> tuple[list[dict], bool]:
        """(every run of one workflow file created at or after `since`, an
        API timestamp; whether that is all of them). GitHub answers such a
        question with at most 1000 runs."""
        runs = self.paginate(f"repos/{owner}/{repo}/actions/workflows/{workflow}/runs", {"created": f">={since}"}, key="workflow_runs", max_pages=max_pages)
        return runs, len(runs) < max_pages * 100

    # Asked by the shift doctor (scripts/doctor.py), which reads each repository where it
    # lives: the forge's client answers the same names (agentlib/forgeread.py, forgechecks.py).

    def runs_list(self, owner: str, repo: str, *, workflow=None, max_pages: int = 1, **query) -> tuple[list[dict], bool]:
        """(the newest runs, of one workflow or of all, held to GitHub's own
        `created`, `status`, `event` and `branch`; whether that is every one)."""
        where = f"repos/{owner}/{repo}/actions/" + (f"workflows/{workflow}/runs" if workflow is not None else "runs")
        runs = self.paginate(where, query, key="workflow_runs", max_pages=max_pages)
        return runs, len(runs) < max_pages * int(query.get("per_page") or 100)

    def jobs_list(self, owner: str, repo: str, run_id: int, *, max_pages: int = 2, **query) -> list[dict]:
        """A run's jobs, the first `max_pages` pages of them; `filter="all"`: every attempt's."""
        return self.paginate(f"repos/{owner}/{repo}/actions/runs/{int(run_id)}/jobs", query or None, key="jobs", max_pages=max_pages)

    def job_said(self, owner: str, repo: str, job_id: int) -> dict:
        """What a finished job said of itself: `notes`, its annotations. `step`,
        the one that failed, is '' here: GitHub's job lists its steps."""
        return {"step": "", "notes": self.paginate(f"repos/{owner}/{repo}/check-runs/{int(job_id)}/annotations", max_pages=1)}

    def tree(self, owner: str, repo: str, sha: str) -> dict:
        """A commit's whole tree: `tree`, each entry with its `path`, `type`, `sha` and `size`."""
        return self.get(f"repos/{owner}/{repo}/git/trees/{sha}", recursive=1) or {}

    def blob(self, owner: str, repo: str, sha: str) -> dict:
        """What a tree's entry names: its `content` in base64 and its `size`."""
        return self.get(f"repos/{owner}/{repo}/git/blobs/{sha}") or {}

    def dir_list(self, owner: str, repo: str, path: str, ref: str | None = None) -> list[dict]:
        """What is in a folder: each `name`, `type` and `sha`. A 404 when it is not there."""
        found = self.get(f"repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}", **({"ref": ref} if ref else {}))
        return found if isinstance(found, list) else []

    def compare(self, owner: str, repo: str, base: str, head: str, files: bool = True, whole: bool = True, **query) -> dict:
        """GitHub's comparison. `files` and `whole` are the forge's, where each costs reads of its own."""
        return self.get(f"repos/{owner}/{repo}/compare/{urllib.parse.quote(base, safe='')}...{urllib.parse.quote(head, safe='')}", **query) or {}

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
        return before_post_job(body)[-tail_bytes:].decode("utf-8", "replace")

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
        written = self.request("POST", f"repos/{owner}/{repo}/issues/{int(number)}/comments", body={"body": body})
        # A line on a ledger's issue (its title noted by runtime.state_issues):
        # noted for the session store too (agentlib/ledgerdirect.py).
        title = (getattr(self, "_ledger_titles", None) or {}).get((repo, int(number)))
        if title:
            try:
                from . import ledgerdirect
                ledgerdirect.note(title, written, body)
            except Exception:  # noqa: BLE001 - a shadow note never fails a write
                pass
        return written

    def update_comment(self, owner: str, repo: str, comment_id: int, body: str) -> dict:
        return self.request("PATCH", f"repos/{owner}/{repo}/issues/comments/{int(comment_id)}", body={"body": body})

    def create_issue(self, owner: str, repo: str, title: str, body: str, labels: list[str], assignees: list[str] | None = None,
                     milestone: int | None = None, *, key: str | None = None) -> dict:
        """`key`: a caller's own, for a ticket that is one per key (agentlib/forgewrite.py on the
        lab forge, through the by-home client). GitHub takes none: a GitHub filing is as before."""
        del key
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
        try:
            answer = self.request("POST", f"repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches", body=body)
        except GitHubError as error:
            # The workflow at `ref` does not declare some of the inputs (it is
            # older or newer than this code: work.yml's `round` gave its place
            # to `subject`, P4b 3c-2). Empty ones are dropped and the dispatch
            # made once more: an empty input counts as absent in a start's
            # binding (agentlib/starts.py `inputs_digest`), so the run is the
            # one its line was written for. One with a value never is.
            dropped = unexpected_empty(error, body["inputs"])
            if not dropped:
                raise
            print(f"::notice::{workflow} at {ref} does not take the empty input(s) {', '.join(dropped)}; dispatched again without them")
            body["inputs"] = {k: v for k, v in body["inputs"].items() if k not in dropped}
            answer = self.request("POST", f"repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches", body=body)
        found = answer.get("workflow_run_id") if isinstance(answer, dict) else None
        return int(found) if isinstance(found, int) and not isinstance(found, bool) and found > 0 else 0


class NoGitHub(GitHub):
    """A client that asks GitHub nothing: every call that would be sent is a GitHubError with `why`."""

    def __init__(self, why: str):
        super().__init__("none")
        self._why = why

    def _open(self, method, url, body=None, accept=None, follow=True):
        raise GitHubError(0, method, urllib.parse.urlsplit(url).path, self._why)
