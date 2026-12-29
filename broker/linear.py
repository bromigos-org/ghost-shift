"""Linear, for the account broker (docs/linear.md in the control repository).

A business that tracks its work in Linear can hand an issue to its agents
("ghosts") the way a Plane business hands a work item: a workspace member
puts the ready label (`ghost-ready`) on it, and what the ghosts do flows
back as comments. The broker holds the business's Linear credentials, files
the lab's secret store fills under `<linear dir>/<business>/`, read on every
request, never at GitHub and never on a model's machine:

  * `client_id` and `client_secret`: the workspace's OAuth app (the
    recommended way). The broker mints an access token with the
    client-credentials grant (POST <Linear's origin>/oauth/token, the id and
    secret as HTTP Basic, scopes OAUTH_SCOPES), keeps it in memory and mints
    a new one at 80% of its life, when Linear refuses it, or when either
    file changes. With both
    files present they are used, and a refusal is the answer (no silent
    fallback, so an app that does not work is seen).
  * `linear_token`: a personal API key, used only when the app's two files
    are not both there.

A credential goes to Linear in the `Authorization` header (the app's
secret in the token request's form), to the address in the Linear
configuration (BROKER_LINEAR_CONFIG) or its /oauth/token and nowhere else:
not in an answer, not in a log line, not in an error's reason.

The tick asks for three things, on the broker's main port and with the same
identity token and checks as for Plane (broker.py `_plane`):

    POST /v1/linear/items    {"projects": ["ENG", ...], "label": "ghost-ready"}
                             -> the ready issues of those teams, in the shape
                                the Plane route answers in (`LinearDesk.items`)
    POST /v1/linear/updates  {"updates": [...]}, exactly as for Plane
                             -> comments, links and state changes on its
                                issues (`LinearDesk.updates`)
    POST /v1/linear/create   {"items": [...]}, exactly as for Plane
                             -> new issues in its teams, each with an id
                                derived from its key, so one sent again is
                                the issue it made (`LinearDesk.create`)

It cannot delete or edit an issue's text, read a comment, or act in
another workspace: the configured workspace (Linear's `urlKey`) must be
the one the key belongs to, or nothing is asked.

Standard library only. broker.py imports it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from credentials import CredentialBook, read_moment

LINEAR_TOKEN_FILE = "linear_token"
CLIENT_ID_FILE = "client_id"
CLIENT_SECRET_FILE = "client_secret"
# What the app's token may do: read the teams' issues, labels and history;
# comment, attach links and change states.
OAUTH_SCOPES = "read,write,issues:create,comments:create"
# With `assignable` in the business's Linear configuration, the app may be an
# issue's delegate (docs/linear.md, "Delegating an issue to the ghosts").
ASSIGNABLE_SCOPE = "app:assignable"
# Who an integration's delegation is by: no user (never a start).
NOBODY = "00000000-0000-0000-0000-000000000000"
OAUTH_RENEW_SHARE = 0.8            # mint anew at 80% of the token's life (Linear's: 30 days)
OAUTH_DEFAULT_SECONDS = 3600       # an answer that gives no expires_in is taken to live this long
LINEAR_API = "https://api.linear.app/graphql"
LINEAR_WEB = "https://linear.app"
MAX_TEAMS = 10
MAX_ITEMS = 25                     # ready issues in one answer, all teams together
# The open issues that are not handed to the ghosts, for the founders' questions
# (docs/linear.md, "Questions for the founders"): the most recently changed first,
# changed in the last WAITING_DAYS, at most WAITING_ITEMS in all, each description
# cut at WAITING_TEXT_CHARS. The tick decides by code which of them wait on a founder.
WAITING_ITEMS = 60
WAITING_PAGES = 2
WAITING_DAYS = 45
WAITING_TEXT_CHARS = 4000
WAITING_COMMENTS, WAITING_COMMENT_CHARS = 5, 600   # an issue's newest comments people wrote, for its question
MAX_NAME_CHARS = 255
MAX_DESCRIPTION_CHARS = 40000      # a description longer than this is cut and marked
MAX_ANSWER_BYTES = 4 * 1024 * 1024
CALL_SECONDS = 10.0
# Linear's own rate limit (HTTP 429, or a GraphQL error RATELIMITED): the call
# waits and is made again, as long as the request's deadline leaves room,
# first after RATE_WAIT_SECONDS, then twice as long each time, at most
# RATE_WAIT_MAX_SECONDS. No count of the broker's own paces the writes.
RATE_WAIT_SECONDS = 1.0
RATE_WAIT_MAX_SECONDS = 30.0
DEADLINE_SECONDS = 60.0            # all of one request's calls to Linear together
CACHE_SECONDS = 300
HISTORY_LAG_SECONDS = 120          # how long an issue's history may lag behind it
DELIVERED_SECONDS = 7 * 86400
MAX_DELIVERED = 10000
PAGES = 5
# Linear's state types, as the groups the tick names (`group:<group>`).
GROUPS = {"triage": "backlog", "backlog": "backlog", "unstarted": "unstarted", "started": "started", "completed": "completed", "canceled": "cancelled"}
# A user's role, in the numbers Plane uses (the tick reads them so): admin,
# member, guest; anyone else (a deactivated user, an app) 0.
ROLE_ADMIN, ROLE_MEMBER, ROLE_GUEST = 20, 15, 5

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# A team by its key (ENG), as a card's close names it; any other `project` an update names is the team's id.
_TEAM_KEY_RE = re.compile(r"[A-Z0-9]{1,12}")
_API_RE = re.compile(r"(https://[A-Za-z0-9.-]{1,200}|http://(127\.0\.0\.1|localhost))(:[0-9]{1,5})?/[A-Za-z0-9._/-]{0,100}")
_WEB_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
_WORKSPACE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
_TOKEN_RE = re.compile(r"[!-~]{16,512}")
_CLIENT_RE = re.compile(r"[!-~]{8,512}")


class ConfigError(ValueError):
    pass


class LinearError(Exception):
    """A call to Linear did not give what was asked. `status` is Linear's
    HTTP answer, 0 for none at all. The reason is for the log: never a
    token, never a body."""

    def __init__(self, reason: str, status: int = 0):
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class LinearSite:
    """One business's Linear: its API's address, the one workspace (its
    `urlKey`) the broker acts in, and its web app's address (for links)."""
    url: str
    workspace: str
    web: str = LINEAR_WEB
    # Whether the app asks for `app:assignable`, so a member can delegate an
    # issue to it (the ghosts' one identity in Linear).
    assignable: bool = False

    @property
    def scopes(self) -> str:
        return OAUTH_SCOPES + ("," + ASSIGNABLE_SCOPE if self.assignable else "")


def _strict(raw: bytes) -> dict:
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def parse_linear_config(text: str, businesses) -> dict:
    """The Linear configuration file (BROKER_LINEAR_CONFIG): JSON, strict.

        {"businesses": {"<business>": {"workspace": "<urlKey>",
                                       "url": "https://api.linear.app/graphql",
                                       "web": "https://linear.app",
                                       "assignable": false}}}

    `url` and `web` are optional (Linear's own). `assignable` (optional,
    false): the app asks Linear for `app:assignable` too, so a member can
    delegate an issue to it; the OAuth app must allow that scope. Only
    businesses of the main configuration may be named; one that is not has
    no Linear (404)."""
    try:
        data = _strict(text.encode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise ConfigError("the Linear configuration is not one JSON object") from error
    if set(data) != {"businesses"} or not isinstance(data["businesses"], dict):
        raise ConfigError("the Linear configuration must be {\"businesses\": {name: site}}")
    sites = {}
    for name, entry in data["businesses"].items():
        if name not in businesses:
            raise ConfigError(f"the Linear configuration names {name!r}, which is not a configured business")
        if not isinstance(entry, dict) or not set(entry) <= {"url", "workspace", "web", "assignable"}:
            raise ConfigError(f"Linear `{name}` must be a mapping of url, workspace, web and assignable")
        if not isinstance(entry.get("assignable", False), bool):
            raise ConfigError(f"Linear `{name}.assignable` must be true or false")
        url, workspace, web = entry.get("url", LINEAR_API), entry.get("workspace"), entry.get("web", LINEAR_WEB)
        if not isinstance(url, str) or not _API_RE.fullmatch(url):
            raise ConfigError(f"Linear `{name}.url` must be an https address (or http on this machine)")
        if not isinstance(workspace, str) or not _WORKSPACE_RE.fullmatch(workspace):
            raise ConfigError(f"Linear `{name}.workspace` must be the workspace's url key")
        if not isinstance(web, str) or not _WEB_RE.fullmatch(web):
            raise ConfigError(f"Linear `{name}.web` must be https://host, no path")
        sites[name] = LinearSite(url=url, workspace=workspace, web=web, assignable=entry.get("assignable", False))
    return sites


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _send(url: str, headers: dict, body: bytes, timeout: float) -> tuple:
    """One POST to Linear: (status, the answer's bytes). No proxy, no
    redirects: the key goes to the configured address and nowhere else."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(MAX_ANSWER_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise LinearError(f"no_answer:{type(error).__name__}") from None
    if len(raw) > MAX_ANSWER_BYTES:
        raise LinearError("answer_too_large", status)
    return status, raw


def _rate_limited(status: int, parsed) -> bool:
    """Linear's answer says its rate limit was reached: HTTP 429, or a
    GraphQL error whose code is RATELIMITED (Linear answers that with 400)."""
    if status == 429:
        return True
    errors = parsed.get("errors") if isinstance(parsed, dict) else None
    return isinstance(errors, list) and any(isinstance(e, dict) and isinstance(e.get("extensions"), dict)
                                            and e["extensions"].get("code") == "RATELIMITED" for e in errors)


def _token_url(api_url: str) -> str:
    """Linear's OAuth token endpoint, on the same origin as its API."""
    parts = urllib.parse.urlsplit(api_url)
    return f"{parts.scheme}://{parts.netloc}/oauth/token"


def _time(value) -> float | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None


def _uuid4(seed: str) -> str:
    raw = bytearray(hashlib.sha256(seed.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    text = raw.hex()
    return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"


def issue_id(workspace: str, key: str) -> str:
    """The id a created issue gets: the same for the same workspace and
    key, every time, shaped as a version-4 UUID (Linear takes a client's id
    for a new issue and refuses a second one with it). The workspace is in
    it because Linear's ids are global: another workspace's same key is
    another issue."""
    return _uuid4(f"ghosts/create/{workspace}/{key}")


def _unescaped(markdown: str) -> str:
    """A comment's words without the escapes `comment_markdown` put in."""
    return re.sub(r"\\(.)", r"\1", markdown).strip()


def _people_comments(node: dict) -> list:
    """An issue's newest comments people wrote (never an app's, so never the
    system's own), newest first: [{at, text}], at most WAITING_COMMENTS,
    each cut at WAITING_COMMENT_CHARS. For the founders' questions: a figure
    the title quoted may have moved since (docs/linear.md)."""
    rows = []
    for comment in ((node.get("comments") or {}).get("nodes") or []) if isinstance(node.get("comments"), dict) else []:
        if (not isinstance(comment, dict) or not isinstance(comment.get("body"), str) or not isinstance(comment.get("createdAt"), str)
                or len(comment["createdAt"]) > 40 or (comment.get("user") or {}).get("app") is not False):
            continue
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", comment["body"]).strip()
        if text:
            rows.append({"at": comment["createdAt"], "text": text[:WAITING_COMMENT_CHARS]})
    return sorted(rows, key=lambda c: c["at"], reverse=True)[:WAITING_COMMENTS]


def comment_id(item: str, key: str) -> str:
    """The id the comment for one update gets: the same for the same item
    and key, every time, shaped as a version-4 UUID (Linear takes a
    client's id for a new comment and refuses a second one with it). It is
    how Linear keeps each update once."""
    return _uuid4(f"ghosts/{item}/{key}")


# Plain text in Linear's Markdown: only what would change how it renders, or
# make it more than its words, is escaped (Linear shows a backslash before
# any other character as it is: "\(", "\-", "\:" on 2026-12-09). A link or an
# image (`[`, `]`), HTML (`<`), code (a backquote), emphasis and strikethrough
# (`*`, `~`, and `_` unless inside a word), a mention (`@` that starts a word),
# and the backslash itself. An address in the text is left whole, so it
# stays a link Linear shows as it is written.
_ADDRESS = re.compile(r"https?://[^\s<>\[\]`*\\\"]+")
_MARKUP = re.compile(r"[\\`*\[\]<~]|(?<![0-9A-Za-z])_|_(?![0-9A-Za-z])|(?<![^\s(])@(?=\w)")


def _escape(text: str) -> str:
    out, at = [], 0
    for found in _ADDRESS.finditer(text):
        out.append(_MARKUP.sub(lambda m: "\\" + m.group(0), text[at:found.start()]))
        out.append(found.group(0))
        at = found.end()
    out.append(_MARKUP.sub(lambda m: "\\" + m.group(0), text[at:]))
    return "".join(out)


def comment_markdown(text: str, links: list) -> str:
    """A comment's Markdown from plain text and links: the text's markup
    characters escaped (`_escape`: nothing in it is a link with a hidden
    address, an image, a mention, emphasis, code or HTML; ordinary
    punctuation stays as written), one paragraph per line; each link one
    list item, its title escaped, its address one the update's check let
    through (no space, no parenthesis, no angle bracket)."""
    escape = _escape
    lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n") if line.strip()]
    out = "\n\n".join(escape(line) for line in lines)
    if links:
        out += "\n\n" + "\n".join(f"- [{escape(link['title'])}]({link['url']})" for link in links)
    return out


_KEY_LINE_RE = re.compile(r"(?:\bKey:|For the system: key)\s+([A-Za-z0-9][A-Za-z0-9/._:-]{0,199})(?![A-Za-z0-9/._-])")
_UNESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|<>~@:&=])")


def key_line(description) -> str | None:
    """The system's key an issue's description names (`doc_markdown`'s last
    line, `For the system: key <key>`, or `Key: <key>`; broker.py
    `description_has_key`'s rule), with Linear's escapes undone: the last
    one, or None."""
    if not isinstance(description, str):
        return None
    found = _KEY_LINE_RE.findall(_UNESCAPE_RE.sub(r"\1", description))
    return found[-1] if found else None


def doc_markdown(doc: dict, key: str) -> str:
    """A created issue's document (broker.py `parse_doc`) as Linear's
    Markdown: `###` headings the broker writes, every text of the tick's
    escaped once (`_escape`: nothing in it is a link, a mention or
    formatting), the details as a list, the key in a small last line."""
    escape = _escape
    out = []
    for section in doc["sections"]:
        lines = [line.strip() for line in section["text"].replace("\r\n", "\n").split("\n") if line.strip()]
        out.append(f"### {escape(section['heading'].strip())}\n\n" + "\n\n".join(escape(line) for line in lines))
    if doc["details"]:
        out.append("### Details for whoever does the work\n\n" + "\n".join(f"- **{escape(d['label'].strip())}:** {escape(' '.join(d['text'].split()))}"
                                                                         for d in doc["details"]))
    out.append(escape("For the system: key " + key))
    return "\n\n".join(out)


_TEAMS = """query GhostTeams($keys: [String!]) {
  organization { urlKey }
  teams(first: 50, filter: {key: {in: $keys}}) { nodes { id key name } }
}"""
_LABELS = """query GhostLabels($label: String!) {
  issueLabels(first: 250, filter: {name: {eqIgnoreCase: $label}}) { nodes { id name team { id } } }
}"""
_READY = """query GhostReady($team: ID!, $labels: [ID!], $after: String) {
  issues(first: 50, after: $after, filter: {team: {id: {eq: $team}}, labels: {some: {id: {in: $labels}}}, state: {type: {nin: ["completed", "canceled"]}}}) {
    nodes {
      id number title description createdAt updatedAt priority dueDate
      creator { id name displayName admin guest active app }
      state { name type }
      labels(first: 50) { nodes { id name parent { name } } }
      delegate { id }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
_DELEGATED = """query GhostDelegated($team: ID!, $app: ID!, $after: String) {
  issues(first: 50, after: $after, filter: {team: {id: {eq: $team}}, delegate: {id: {eq: $app}}, state: {type: {nin: ["completed", "canceled"]}}}) {
    nodes {
      id number title description createdAt updatedAt priority dueDate
      creator { id name displayName admin guest active app }
      state { name type }
      labels(first: 50) { nodes { id name parent { name } } }
      delegate { id }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
# The open issues changed lately, not handed to the ghosts, for the founders' questions.
_WAITING = """query GhostWaiting($team: ID!, $since: DateTimeOrDuration!, $after: String) {
  issues(first: 50, after: $after, orderBy: updatedAt, filter: {team: {id: {eq: $team}}, updatedAt: {gt: $since},
         state: {type: {nin: ["completed", "canceled"]}}}) {
    nodes {
      id identifier number title description createdAt updatedAt url
      creator { id name displayName admin guest active app }
      assignee { id name displayName }
      state { name type }
      labels(first: 50) { nodes { id name parent { name } } }
      delegate { id }
      comments(first: 10, orderBy: createdAt) { nodes { body createdAt user { app } } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
# The open issues that carry one of the founders' labels by name (business.yml
# `founder_labels`, `money_labels`, `activation_labels`), however long ago they
# changed: asked first, so the window of the issues changed lately never drops them.
_WAITING_LABELED = """query GhostWaitingLabeled($team: ID!, $names: [String!], $after: String) {
  issues(first: 50, after: $after, orderBy: updatedAt, filter: {team: {id: {eq: $team}}, labels: {some: {name: {in: $names}}},
         state: {type: {nin: ["completed", "canceled"]}}}) {
    nodes {
      id identifier number title description createdAt updatedAt url
      creator { id name displayName admin guest active app }
      assignee { id name displayName }
      state { name type }
      labels(first: 50) { nodes { id name parent { name } } }
      delegate { id }
      comments(first: 10, orderBy: createdAt) { nodes { body createdAt user { app } } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
# A label by name with its group, for the founders' answers: the ready label and `repo` › `<name>` (or `repo:<name>`).
_LABELS_NAMED = """query GhostLabelsNamed($names: [String!]) {
  issueLabels(first: 250, filter: {name: {in: $names}}) { nodes { id name isGroup team { id } parent { name } } }
}"""
_LABELS_CHANGE = """mutation GhostLabelsChange($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success } }"""
_VIEWER = """query GhostViewer { viewer { id app } }"""
_HISTORY = """query GhostHistory($id: String!) {
  issue(id: $id) { history(first: 100) {
    nodes { createdAt addedLabelIds updatedDescription toDelegate { id } actor { id name displayName admin guest active app } }
    pageInfo { hasNextPage }
  } }
}"""
_STATES = """query GhostStates($team: String!) {
  team(id: $team) { states(first: 100) { nodes { id name type position } } }
}"""
_COMMENT = """query GhostComment($id: String!) { comment(id: $id) { id } }"""
_COMMENT_CREATE = """mutation GhostCommentCreate($input: CommentCreateInput!) { commentCreate(input: $input) { success } }"""
# A comment edited in place (the lead's question asked again): the issue's comments the app wrote, then the one edited.
_ISSUE_COMMENTS = """query GhostIssueComments($id: String!) { issue(id: $id) { comments(first: 100) { nodes { id body createdAt user { app } } } } }"""
_COMMENT_UPDATE = """mutation GhostCommentUpdate($id: String!, $input: CommentUpdateInput!) { commentUpdate(id: $id, input: $input) { success } }"""
# The families of comments an update may edit in place (`replace`): how each one's words start. `asked`: the
# lead's question on the item it is about (lead/asking.py `comment_text`).
REPLACE_FAMILIES = {"asked": "Question for the founders ("}
_LINK = """mutation GhostLink($input: AttachmentCreateInput!) { attachmentCreate(input: $input) { success } }"""
_STATE = """mutation GhostState($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success } }"""
_TITLE = """mutation GhostTitle($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success } }"""
_DELEGATE = """mutation GhostDelegate($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success } }"""
_ISSUE = """query GhostIssue($id: String!) { issue(id: $id) { id identifier url } }"""
_ISSUE_CREATE = """mutation GhostIssueCreate($input: IssueCreateInput!) { issueCreate(input: $input) { success issue { id identifier url } } }"""
_USERS = """query GhostUsers($first: Int!) { users(first: $first) { nodes { id name displayName admin guest active } } }"""
_LABEL_CREATE = """mutation GhostLabelCreate($input: IssueLabelCreateInput!) { issueLabelCreate(input: $input) { success issueLabel { id } } }"""
_ISSUE_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}/[A-Za-z0-9._~/%-]{0,300}")
_IDENTIFIER_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_OPEN = """query GhostOpen($team: ID!, $after: String) {
  issues(first: 50, after: $after, orderBy: updatedAt, filter: {team: {id: {eq: $team}}, state: {type: {nin: ["completed", "canceled"]}}}) {
    nodes {
      id identifier title description updatedAt url
      state { name type }
      assignee { name displayName }
      labels(first: 20) { nodes { name parent { name } } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
# A snapshot's closed issues (`LinearDesk.snapshot`): done or cancelled since
# `since`, archived ones too (Linear archives closed issues on its own), with
# the description only for the system's key line.
_CLOSED = """query GhostClosed($team: ID!, $since: DateTimeOrDuration!, $after: String) {
  issues(first: 100, after: $after, orderBy: updatedAt, includeArchived: true, filter: {team: {id: {eq: $team}},
         or: [{completedAt: {gt: $since}}, {canceledAt: {gt: $since}}]}) {
    nodes {
      id identifier title description updatedAt completedAt canceledAt url
      state { name type }
      assignee { name displayName }
      labels(first: 20) { nodes { name parent { name } } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
# The tracker index for the session store (docs/sessions.md, "The tracker"):
# a team's open issues and those changed since `since`, metadata only (never a
# description or a comment), and its cycles.
_INDEX = """query GhostIndex($team: ID!, $since: DateTimeOrDuration!, $after: String) {
  viewer { id }
  issues(first: 50, after: $after, orderBy: updatedAt, filter: {team: {id: {eq: $team}},
         or: [{state: {type: {nin: ["completed", "canceled"]}}}, {updatedAt: {gt: $since}}]}) {
    nodes {
      id identifier title createdAt updatedAt priority dueDate
      state { name type }
      assignee { id name displayName }
      creator { id }
      cycle { id }
      project { id }
      labels(first: 10) { nodes { name } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
# The team's cycles and its Linear projects (the store's modules, so a line
# of work is named for its project, as Plane's modules are), in the one call
# the index already made per team.
_INDEX_CYCLES = """query GhostIndexCycles($team: String!) {
  team(id: $team) {
    cycles(first: 50) { nodes { id name number startsAt endsAt archivedAt } }
    projects(first: 100) { nodes { id name startDate targetDate archivedAt status { name } } }
  }
}"""
# The team's catalog (docs/tickets.md, "The tracker's catalog"): its cycles,
# its projects (the catalog's "modules"), its labels and its estimate scale.
_CATALOG = """query GhostCatalog($team: String!) {
  team(id: $team) {
    issueEstimationType issueEstimationAllowZero issueEstimationExtended
    cycles(first: 100) { nodes { id name number startsAt endsAt archivedAt } }
    projects(first: 100) { nodes { id name description startDate targetDate archivedAt status { name } } }
    labels(first: 250) { nodes { id name description isGroup archivedAt parent { name } } }
  }
}"""
# A team's estimate scale by its type (Linear's settings: the values an
# issue's `estimate` takes). T-shirt sizes are stored as numbers Linear does
# not publish, so no size is offered or set for a T-shirt team.
ESTIMATE_SCALES = {"exponential": ([1, 2, 4, 8, 16], [32, 64]), "fibonacci": ([1, 2, 3, 5, 8], [13, 21]), "linear": ([1, 2, 3, 4, 5], [6, 7])}
MAX_CATALOG_ENTRIES = 100
MAX_CATALOG_REFS = 300
# The system's own labels (broker.py `_CREATE_LABEL_RE`, the same pattern):
# made in the team when missing. Any other label is only found.
SYSTEM_LABEL_RE = re.compile(r"agent-filed|meeting:[0-9]{4}-[0-9]{2}-[0-9]{2}|board:(todo|research)|roadmap|from:[A-Za-z0-9._-]{1,100}(#[0-9]{1,9})?"
                             r"|kind:[a-z][a-z0-9-]{0,30}")
_CATALOG_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 :._/+-]{0,49}")
_DAY_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
# The tracker hub's mirror (docs/hub.md): the issues a business's ghosts
# work on, by id, with who created each, and the identity the broker acts as
# (the workspace's OAuth app, a trusted author of what it filed itself).
_MIRROR = """query GhostMirror($ids: [ID!]) {
  viewer { id }
  issues(first: 50, filter: {id: {in: $ids}}) {
    nodes { id identifier title description priority url archivedAt creator { id } state { type } }
  }
}"""
# One issue's description, for VECTOR's seat (`describe`): of the named team alone.
_DESCRIBE = """query GhostDescribe($id: ID!, $team: ID!) {
  issues(first: 1, filter: {id: {eq: $id}, team: {id: {eq: $team}}}) { nodes { id description } }
}"""
# A call's record (docs/meetings.md): the documents of the meetings project
# whose title holds the call's date, newest first.
_MEETING = """query GhostMeeting($project: String!, $title: String!, $first: Int!) {
  documents(first: $first, orderBy: updatedAt, filter: {project: {name: {eqIgnoreCase: $project}}, title: {containsIgnoreCase: $title}}) {
    nodes { id title url updatedAt content }
  }
}"""
MEETING_CHARS = 400_000
_MEETING_DATE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_DOCUMENTS = """query GhostDocuments($project: String!, $first: Int!) {
  documents(first: $first, orderBy: updatedAt, filter: {project: {name: {eqIgnoreCase: $project}}}) { nodes { id title url updatedAt content } }
}"""
# A snapshot (`LinearDesk.snapshot`, the broker's MAX_SNAPSHOT_ITEMS and
# MAX_SNAPSHOT_CLOSED): every open issue up to SNAPSHOT_ITEMS, all teams
# together, read SNAPSHOT_PAGES pages of 50 deep per team (150 in at most 5
# pages until 2026-12-11: NORTHWIND's snapshot left out 99 open issues), and the
# issues closed in the last SNAPSHOT_CLOSED_DAYS, up to SNAPSHOT_CLOSED_ITEMS.
SNAPSHOT_ITEMS = 400
SNAPSHOT_PAGES = 10
SNAPSHOT_CLOSED_ITEMS = 300
SNAPSHOT_CLOSED_PAGES = 4
SNAPSHOT_CLOSED_DAYS = 30
# The tracker index (`LinearDesk.index`).
INDEX_ITEMS = 1000
INDEX_PAGES = 10
# The Linear projects of a team the index names as modules (Plane: MAX_INDEX_MODULES).
INDEX_MODULES = 100
INDEX_CLOSED_DAYS = 30
INDEX_TITLE_CHARS = 120
LINEAR_PRIORITY = {"none": 0, "urgent": 1, "high": 2, "medium": 3, "low": 4}
INDEX_PRIORITY = {0: "none", 1: "urgent", 2: "high", 3: "medium", 4: "low"}


def _day(value) -> str | None:
    """A date (YYYY-MM-DD) from Linear's date or time."""
    return value[:10] if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}([T ][0-9:.]+Z?([+-][0-9:]+)?)?", value) else None
SNAPSHOT_TEXT_CHARS = 1500
SNAPSHOT_DOCUMENTS = 30
_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}/[A-Za-z0-9._~/%-]{0,300}")
_IDENT_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")


def _role(user) -> tuple[str, int] | None:
    """(name, role) of a Linear user, or None for no user."""
    if not isinstance(user, dict) or not isinstance(user.get("id"), str) or not _UUID_RE.fullmatch(user["id"]):
        return None
    name = user.get("displayName") if isinstance(user.get("displayName"), str) else (user.get("name") if isinstance(user.get("name"), str) else "")
    if user.get("active") is not True or user.get("app") is True:
        role = 0
    elif user.get("guest") is True:
        role = ROLE_GUEST
    elif user.get("admin") is True:
        role = ROLE_ADMIN
    else:
        role = ROLE_MEMBER
    return name[:100], role


def ready_setter(entries: list, ready: set, creator, created) -> tuple:
    """(the user who made an issue ready, when), by its whole history: whoever
    the newest entry that adds or removes the ready label (`ready`: its ids)
    names, when it adds it; the creator when no entry does either, for the
    label was on when the issue was made. (None, None) when that is nobody:
    the newest one takes it off or names no user (an automation), two at one
    moment disagree, or one has no time. The caller has read every entry (or
    as far as `ready_settled` asks), long enough after the issue's last change,
    and judges the user's role."""
    words = []
    for entry in entries:
        added, removed = ({str(i) for i in entry.get(key) or []} & ready if isinstance(entry.get(key), list) else set()
                          for key in ("addedLabelIds", "removedLabelIds"))
        if added or removed:
            at = _time(entry.get("createdAt"))
            if at is None:
                return None, None
            words.append((at, bool(added) and not removed, entry))
    if not words:
        return (creator, created) if _role(creator) is not None else (None, None)
    newest = max(at for at, _on, _entry in words)
    last = [(on, entry) for at, on, entry in words if at == newest]
    actor = last[0][1].get("actor")
    if _role(actor) is None or any(not on or not isinstance(entry.get("actor"), dict) or entry["actor"].get("id") != actor["id"] for on, entry in last):
        return None, None
    return actor, last[0][1]["createdAt"]


def ready_settled(entries: list, ready: set) -> bool:
    """Whether the pages of an issue's history not read yet can't change who
    made it ready: by their own times these entries run from new to old, and
    already past the newest one about the ready label. So putting the label
    on again always counts, however long the history is."""
    times = [_time(entry.get("createdAt")) for entry in entries]
    if None in times or any(later > earlier for earlier, later in zip(times, times[1:])):
        return False
    return any(at > times[-1] and any(isinstance(entry.get(key), list) and {str(i) for i in entry[key]} & ready
                                      for key in ("addedLabelIds", "removedLabelIds")) for at, entry in zip(times, entries))


def _writers(creator, history: list, more: bool) -> list | None:
    """Who wrote an issue's description: its creator and every user its
    history shows changing the description, each once with their role. None
    when that cannot be told: no creator, a change without a user (an app),
    or a history longer than one page. The tick lets the description's
    `agent-may-edit:` lines count only when every one of them is a member
    or an admin (docs/linear.md)."""
    first = _role(creator)
    if first is None or more:
        return None
    found = {creator["id"]: first}
    for entry in history:
        if entry.get("updatedDescription") is not True:
            continue
        who = _role(entry.get("actor"))
        if who is None:
            return None
        found.setdefault(entry["actor"]["id"], who)
    return [{"id": user, "name": held[0], "role": held[1]} for user, held in found.items()]


def _not_found(errors) -> bool:
    return any(isinstance(e, dict) and ("not found" in str(e.get("message", "")).lower()
                                        or str((e.get("extensions") or {}).get("code", "")).upper() in ("ENTITY_NOT_FOUND", "NOT_FOUND"))
               for e in errors or [])


def _already(errors) -> bool:
    return any(isinstance(e, dict) and re.search(r"already exists|duplicate|conflict", str(e.get("message", "")), re.I) for e in errors or [])


class LinearDesk:
    """The broker's way to each business's Linear. Like broker.py
    `PlaneDesk`: a site per business, the key read from
    `<token_dir>/<business>/linear_token` on every request (a rotated key, or
    a bot user's in place of a person's, works on the next request), three
    things the tick may ask (`items`, `updates`, `create`), and one a
    schedule's observe job may (`snapshot`, read only), nothing more.

    In memory: the teams', labels' and states' ids (a few minutes), and the
    keys of the updates Linear already has (`delivered`, a week). A restart
    forgets both; Linear itself refuses a second comment with the same id
    (`comment_id`), so nothing is said twice."""

    def __init__(self, sites: dict | None = None, token_dir: str = "", send=_send, clock=time.time, monotonic=time.monotonic, sleep=time.sleep):
        self.sites = dict(sites or {})
        self.token_dir = token_dir
        self._send = send
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Lock()
        self._cache: dict = {}
        self._delivered: dict = {}
        # business -> (fingerprint of the app's id and secret, access token,
        # renew at (monotonic)). In memory only; a restart mints anew.
        self._minted: dict = {}
        # What the shift doctor sees of the credential (credentials.py):
        # when Linear last took it and last refused it, and when the app's
        # access token expires. Never a value.
        self.book = CredentialBook(clock)

    def expires_at(self, business: str, kind: str) -> float | None:
        """When the credential in use expires, from the operator's metadata
        file beside it (`client_secret_expires` for the app,
        `linear_token_expires` for a personal key), or None."""
        name = {"app": CLIENT_SECRET_FILE, "key": LINEAR_TOKEN_FILE}.get(kind)
        if not self.token_dir or name is None:
            return None
        return read_moment(os.path.join(self.token_dir, business, name + "_expires"))

    def _note(self, business: str | None, kind: str, status: int, reason: str = "") -> None:
        if business is None:
            return
        if status in (400, 401, 403) and reason:
            self.book.refused(business, "linear", kind, reason)
        elif status in (401, 403):
            self.book.refused(business, "linear", kind, f"http_{status}")
        elif status == 200:
            self.book.ok(business, "linear", kind)

    def _file(self, business: str, name: str, pattern) -> str | None:
        if not self.token_dir:
            return None
        try:
            with open(os.path.join(self.token_dir, business, name), "rb") as handle:
                raw = handle.read(1024)
            value = raw.decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if pattern.fullmatch(value) else None

    def token(self, business: str) -> str | None:
        """The personal API key (`linear_token`), or None."""
        return self._file(business, LINEAR_TOKEN_FILE, _TOKEN_RE)

    def client(self, business: str) -> tuple | None:
        """The OAuth app's (client id, client secret), when both files are
        there and well formed; else None."""
        client_id = self._file(business, CLIENT_ID_FILE, _CLIENT_RE)
        secret = self._file(business, CLIENT_SECRET_FILE, _CLIENT_RE)
        return (client_id, secret) if client_id and secret else None

    def credential_kind(self, business: str) -> str:
        """Which credential a request would use now: `app`, `key` or `none`.
        For the start line; says nothing of the values."""
        return "app" if self.client(business) else "key" if self.token(business) else "none"

    def credential(self, business: str, site: LinearSite, deadline: float) -> str:
        """The token a request sends: the app's access token (minted or
        held) when the app's two files are there, else the personal key.
        Raises LinearError (`no_token` when there is neither)."""
        client = self.client(business)
        if client is None:
            token = self.token(business)
            if token is None:
                raise LinearError("no_token")
            return token
        return self._app_token(business, site, client, deadline)

    def _app_token(self, business: str, site: LinearSite, client: tuple, deadline: float) -> str:
        client_id, secret = client
        fingerprint = hashlib.sha256(f"{client_id}\0{secret}\0{site.scopes}".encode("ascii")).hexdigest()
        now = self._monotonic()
        with self._lock:
            held = self._minted.get(business)
            if held and held[0] == fingerprint and now < held[2]:
                return held[1]
        remaining = deadline - now
        if remaining <= 0:
            raise LinearError("deadline")
        # The app's id and secret as HTTP Basic, the grant and the scopes in
        # the form (what Linear answered when the NORTHWIND app was checked).
        body = urllib.parse.urlencode({"grant_type": "client_credentials", "scope": site.scopes}).encode("ascii")
        basic = base64.b64encode(f"{client_id}:{secret}".encode("ascii")).decode("ascii")
        headers = {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        status, raw = self._send(_token_url(site.url), headers, body, min(CALL_SECONDS, remaining))
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, RecursionError, UnicodeDecodeError):
            parsed = None
        if status != 200 or not isinstance(parsed, dict):
            self._note(business, "oauth_app", status, f"oauth_token_{status}")
            raise LinearError(f"oauth_token_{status}", status)
        token, kind, expires = parsed.get("access_token"), parsed.get("token_type", "Bearer"), parsed.get("expires_in", OAUTH_DEFAULT_SECONDS)
        if (not isinstance(token, str) or not _TOKEN_RE.fullmatch(token) or token.startswith("lin_api_")
                or not isinstance(kind, str) or kind.lower() != "bearer"
                or isinstance(expires, bool) or not isinstance(expires, (int, float)) or not 60 <= expires <= 10 * 365 * 86400):
            raise LinearError("oauth_token_shape", status)
        renew_at = now + expires * OAUTH_RENEW_SHARE
        with self._lock:
            self._minted[business] = (fingerprint, token, renew_at)
        wall = self._clock()
        self.book.ok(business, "linear", "oauth_app", expires_at=wall + expires, renews_at=wall + expires * OAUTH_RENEW_SHARE)
        return token

    def _forget(self, token: str) -> None:
        """Linear refused this token: a minted one is minted anew next time."""
        with self._lock:
            for business, held in list(self._minted.items()):
                if held[1] == token:
                    del self._minted[business]

    # ------------------------------------------------------------ calls

    def _ask(self, site: LinearSite, token: str, query: str, variables: dict, deadline: float) -> tuple:
        """(data, errors) of one GraphQL request. Raises LinearError when
        the time is used up, nothing answered, or the answer is not
        GraphQL's."""
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            raise LinearError("deadline")
        # A personal API key goes as it is; an OAuth token as a bearer.
        authorization = token if token.startswith("lin_api_") else f"Bearer {token}"
        headers = {"Authorization": authorization, "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
        body = json.dumps({"query": query, "variables": variables}, separators=(",", ":")).encode("utf-8")
        started, waited, wait = self._monotonic(), 0.0, RATE_WAIT_SECONDS
        while True:
            status, raw = self._send(site.url, headers, body, min(CALL_SECONDS, remaining))
            self._note(next((name for name, known in self.sites.items() if known is site), None), "api_key" if token.startswith("lin_api_") else "oauth_app",
                       status)
            if status == 401:
                self._forget(token)
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except (ValueError, RecursionError):
                parsed = None
            if not _rate_limited(status, parsed):
                break
            # Linear's own limit: wait and ask again while the deadline leaves room (a clock that stands still in a
            # test counts the waits instead).
            remaining = deadline - max(self._monotonic(), started + waited)
            if wait >= remaining:
                raise LinearError("rate_limited", status)
            self._sleep(wait)
            waited += wait
            remaining -= wait
            wait = min(wait * 2, RATE_WAIT_MAX_SECONDS)
        if status != 200 or not isinstance(parsed, dict):
            name = re.search(r"(query|mutation) (\w+)", query)
            raise LinearError(f"{name.group(2) if name else 'call'}_{status}", status)
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        errors = parsed.get("errors") if isinstance(parsed.get("errors"), list) else []
        return data, errors

    def _data(self, site, token, query, variables, deadline) -> dict:
        data, errors = self._ask(site, token, query, variables, deadline)
        if errors:
            name = re.search(r"(query|mutation) (\w+)", query)
            raise LinearError(f"{name.group(2) if name else 'call'}_errors", 200)
        return data

    def _cached(self, key: tuple, make):
        now = self._monotonic()
        with self._lock:
            held = self._cache.get(key)
            if held and now - held[0] < CACHE_SECONDS:
                return held[1]
        value = make()
        with self._lock:
            self._cache[key] = (now, value)
        return value

    def _teams(self, business, site, token, keys: tuple, deadline) -> dict:
        """{team key: team id}, after checking the key's workspace is the
        configured one."""
        workspace, found, _names = self._team_lookup(business, site, token, keys, deadline)
        if workspace != site.workspace:
            raise LinearError("other_workspace")
        return found

    def team_id(self, business: str, key: str) -> str | None:
        """The id of the business's team of this key, or None: what an update
        names as its `project` (VECTOR's seat's writes, seatwrites.py, know
        an item's team by its key). Raises LinearError as `_teams` does."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        return self._teams(business, site, token, (key,), deadline).get(key)

    def team_of(self, business: str, issue: str) -> str:
        """The key of the team an issue is in (the ENG of ENG-3). Raises LinearError."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        found = self._lookup(site, self.credential(business, site, deadline), issue, deadline) or {}
        if not _IDENTIFIER_RE.fullmatch(str(found.get("identifier") or "")):
            raise LinearError("unknown_issue")
        return found["identifier"].rsplit("-", 1)[0]

    def _team_lookup(self, business, site, token, keys: tuple, deadline) -> tuple:
        """(workspace, {team key: team id}, {team key: its display name}), cached."""
        def make():
            data = self._data(site, token, _TEAMS, {"keys": list(keys)}, deadline)
            workspace = (data.get("organization") or {}).get("urlKey")
            found, names = {}, {}
            for node in ((data.get("teams") or {}).get("nodes") or []):
                if isinstance(node, dict) and isinstance(node.get("key"), str) and isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"]):
                    found[node["key"]] = node["id"]
                    names[node["key"]] = " ".join(str(node.get("name") or "").split())[:80]
            return workspace, found, names
        return self._cached((business, "teams", keys), make)

    def _labels(self, business, site, token, label: str, deadline) -> list:
        """[(label id, team id or None)] of the labels named `label`."""
        def make():
            data = self._data(site, token, _LABELS, {"label": label}, deadline)
            found = []
            for node in ((data.get("issueLabels") or {}).get("nodes") or []):
                if (isinstance(node, dict) and isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"]) and isinstance(node.get("name"), str)
                        and node["name"].casefold() == label.casefold()):
                    team = (node.get("team") or {}).get("id") if isinstance(node.get("team"), dict) else None
                    found.append((node["id"], team if isinstance(team, str) else None))
            return found
        return self._cached((business, "labels", label.casefold()), make)

    def _states(self, business, site, token, team: str, deadline) -> dict:
        def make():
            data = self._data(site, token, _STATES, {"team": team}, deadline)
            found = {}
            for node in (((data.get("team") or {}).get("states") or {}).get("nodes") or []):
                if (isinstance(node, dict) and isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"]) and isinstance(node.get("name"), str)
                        and node.get("type") in GROUPS):
                    position = node.get("position") if isinstance(node.get("position"), (int, float)) and not isinstance(node.get("position"), bool) else 0
                    found[node["id"]] = {"name": node["name"][:100], "group": GROUPS[node["type"]], "position": position}
            return found
        return self._cached((business, "states", team), make)

    # ---------------------------------------------------------- catalog

    def _catalog_rows(self, business, site, token, team: str, deadline) -> dict:
        """The team's catalog with ids, for the create route: {modules,
        cycles, labels, estimates}. Cached like the rest."""
        def make():
            data = self._data(site, token, _CATALOG, {"team": team}, deadline)
            node = data.get("team") if isinstance(data.get("team"), dict) else {}

            def text(value, high=200):
                return " ".join(value.split())[:high] if isinstance(value, str) else ""

            def day(value):
                return value[:10] if isinstance(value, str) and _DAY_RE.fullmatch(value[:10]) else None

            def nodes(key):
                return [n for n in ((node.get(key) or {}).get("nodes") or []) if isinstance(n, dict) and isinstance(n.get("id"), str)
                        and _UUID_RE.fullmatch(n["id"]) and not n.get("archivedAt")]

            modules = [{"id": n["id"], "name": text(n.get("name")), "status": text((n.get("status") or {}).get("name") if isinstance(n.get("status"), dict) else "", 20),
                        "start": day(n.get("startDate")), "target": day(n.get("targetDate")), "about": text(n.get("description"))}
                       for n in nodes("projects") if text(n.get("name"))][:MAX_CATALOG_ENTRIES]
            cycles = []
            for n in nodes("cycles"):
                number = n.get("number") if isinstance(n.get("number"), (int, float)) and not isinstance(n.get("number"), bool) else None
                name = text(n.get("name")) or (f"Cycle {int(number)}" if number is not None else "")
                if name:
                    cycles.append({"id": n["id"], "name": name, "start": day(n.get("startsAt")), "end": day(n.get("endsAt"))})
            labels = []
            for n in nodes("labels"):
                name = n.get("name")
                parent = (n.get("parent") or {}).get("name") if isinstance(n.get("parent"), dict) else None
                shown = f"{parent}:{name}" if isinstance(parent, str) and isinstance(name, str) else name
                if (isinstance(shown, str) and not n.get("isGroup") and _CATALOG_LABEL_RE.fullmatch(shown) and not SYSTEM_LABEL_RE.fullmatch(shown)
                        and not shown.casefold().rstrip().endswith("ready")):
                    labels.append({"id": n["id"], "name": shown, "about": text(n.get("description"))})
            kind = node.get("issueEstimationType")
            base, extra = ESTIMATE_SCALES.get(kind, ([], []))
            values = ([0] if base and node.get("issueEstimationAllowZero") is True else []) + base + (extra if node.get("issueEstimationExtended") is True else [])
            return {"modules": modules, "cycles": cycles[:MAX_CATALOG_ENTRIES], "labels": sorted(labels, key=lambda r: r["name"].casefold())[:MAX_CATALOG_ENTRIES],
                    "estimates": [str(v) for v in values]}
        return self._cached((business, "catalog", team), make)

    def _open_refs(self, business, site, token, team: str, deadline) -> list:
        def make():
            refs, after = [], None
            for _ in range(PAGES):
                data = self._data(site, token, _OPEN, {"team": team, "after": after}, deadline)
                page = data.get("issues") or {}
                refs += [n["identifier"] for n in page.get("nodes") or [] if isinstance(n, dict) and isinstance(n.get("identifier"), str)
                         and _IDENTIFIER_RE.fullmatch(n["identifier"])]
                info = page.get("pageInfo") or {}
                after = info.get("endCursor") if info.get("hasNextPage") is True else None
                if not isinstance(after, str) or not after or len(refs) >= MAX_CATALOG_REFS:
                    break
            return refs[:MAX_CATALOG_REFS]
        return self._cached((business, "refs", team), make)

    def catalog(self, business: str, site, token, team: str, deadline) -> dict | None:
        """What a ticket's optional fields may name in this team, in the
        shape the Plane desk gives (broker.py `PlaneDesk.catalog`): its
        projects as modules, its cycles with current and next, its labels
        (a label in a group as `<group>:<name>`), its estimate scale and the
        refs of its open issues. Names, dates and refs; no id. None when
        Linear did not give it."""
        from broker import catalog_cycles  # the one rule for current and next

        try:
            rows = self._catalog_rows(business, site, token, team, deadline)
            refs = self._open_refs(business, site, token, team, deadline)
        except LinearError:
            return None
        today = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
        return {"modules": [{k: v for k, v in m.items() if k != "id"} for m in rows["modules"]],
                "cycles": [{k: v for k, v in c.items() if k != "id"} for c in catalog_cycles(rows["cycles"], today)],
                "labels": [{k: v for k, v in label.items() if k != "id"} for label in rows["labels"]], "estimates": list(rows["estimates"]), "refs": refs}

    # ------------------------------------------------------------ items

    def app_id(self, business: str, site: LinearSite, token: str, deadline: float) -> str | None:
        """The app's own user id (`viewer`, asked with the app's token), when
        the business's credential is its OAuth app and the app is
        `assignable`; else None: nothing can be delegated to a personal key."""
        if not site.assignable or self.credential_kind(business) != "app":
            return None

        def make():
            data = self._data(site, token, _VIEWER, {}, deadline)
            viewer = data.get("viewer") if isinstance(data.get("viewer"), dict) else {}
            found = viewer.get("id")
            return found if isinstance(found, str) and _UUID_RE.fullmatch(found) and viewer.get("app") is True else None
        return self._cached((business, "viewer"), make)

    def _pages(self, site, token, query: str, variables: dict, deadline) -> list:
        return self._pages_read(site, token, query, variables, PAGES, deadline)[0]

    def items(self, business: str, teams: tuple, label: str, accounts: dict | None = None, start: tuple = (), intake: bool = False,
              waiting: bool | tuple = False) -> dict:
        """The issues of these teams handed to the ghosts and not done or
        cancelled, oldest first, at most MAX_ITEMS in all, in the shape the
        Plane route answers in: those that carry the ready label, and (with
        `ghosts` in `start`) those delegated to the broker's app, the
        ghosts' one identity in Linear. For each: its description (Linear's
        Markdown, cut at MAX_DESCRIPTION_CHARS and then marked `truncated`),
        its labels by name (a label in a group as `<group>:<name>`, so a
        group `repo` with a label `app` is `repo:app`), its state by name and
        group, its delegate as its one ghost assignee, who made it ready (the
        user who last added the label, the issue's history, or its creator
        when no history entry added it and the issue has been quiet for a
        while) and who delegated it to the app (the same way); their role.
        `ready_by` or `assigned_by` is null while that cannot be told yet.
        Linear has no ghost accounts and no intake (`accounts`, `intake`
        are Plane's). With `waiting`, each team also lists its open issues
        that are not handed to the ghosts (`waiting`, `_waiting`), for the
        founders' questions; `waiting` as label names: those that carry one
        of them first, however long ago they changed. Raises LinearError."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        known = self._teams(business, site, token, tuple(teams), deadline)
        labels = self._labels(business, site, token, label, deadline)
        app = self.app_id(business, site, token, deadline) if "ghosts" in start else None
        out, left = [], MAX_ITEMS
        for key in teams:
            team = known.get(key)
            if team is None:
                out.append({"identifier": key, "id": None, "label": False, "items": [], "more": 0})
                continue
            ready = sorted({label_id for label_id, owner in labels if owner in (None, team)})
            entry = {"identifier": key, "id": team, "label": bool(ready), "items": [], "more": 0,
                     "catalog": self.catalog(business, site, token, team, deadline)}
            out.append(entry)
            if not ready and not app:
                continue
            nodes = self._pages(site, token, _READY, {"team": team, "labels": ready}, deadline) if ready else []
            if app:
                seen = {node.get("id") for node in nodes}
                nodes += [node for node in self._pages(site, token, _DELEGATED, {"team": team, "app": app}, deadline) if node.get("id") not in seen]
            candidates = []
            for node in nodes:
                state = node.get("state") if isinstance(node.get("state"), dict) else {}
                if not (isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])) or state.get("type") not in GROUPS:
                    continue
                if GROUPS[state["type"]] in ("completed", "cancelled"):
                    continue
                candidates.append(node)
            candidates.sort(key=lambda node: (_time(node.get("createdAt")) or 0.0, node["id"]))
            for node in candidates:
                if left <= 0:
                    entry["more"] += 1
                    continue
                left -= 1
                entry["items"].append(self._item(site, token, node, set(ready), deadline, app))
        if waiting:
            room = WAITING_ITEMS
            for entry in out:
                if entry["id"] is None:
                    continue
                ready = {label_id for label_id, owner in labels if owner in (None, entry["id"])}
                names = tuple(waiting) if isinstance(waiting, (tuple, list)) else ()
                entry["waiting"], entry["waiting_more"] = self._waiting(site, token, entry["id"], ready, app, room, deadline, names)
                room -= len(entry["waiting"])
        # `assignment`: this broker takes `start` and an update's `assignee`;
        # `delegation`: the app can be an issue's delegate here.
        return {"schema": 1, "workspace": site.workspace, "web": site.web, "projects": out, "assignment": True, "delegation": bool(app), "renders": ["doc"]}

    def _waiting(self, site, token, team: str, ready: set, app: str | None, room: int, deadline, names: tuple = ()) -> tuple:
        """A team's open issues changed in the last WAITING_DAYS that carry no
        ready label and are not delegated to the app, the most recently
        changed first, at most `room`: ([issue], how many more). Each as a
        ready item is shaped (`_item`, without its history: nobody handed it
        over), its description cut at WAITING_TEXT_CHARS, with its number,
        its address rebuilt from its number, its assignee's name and its
        creator's role. Read only: what waits on a founder is the tick's to
        decide (docs/linear.md, "Questions for the founders"). With label
        `names`, the open issues that carry one of them come first, however
        long ago they changed (NORTHWIND, 2026-12-09: ticket 7, ticket 2414 and
        ticket 2418 fell out of the 60 changed lately once new issues came)."""
        since = datetime.fromtimestamp(self._clock() - WAITING_DAYS * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        nodes, after = [], None
        if names:
            for _ in range(WAITING_PAGES):
                data = self._data(site, token, _WAITING_LABELED, {"team": team, "names": list(names), "after": after}, deadline)
                page = data.get("issues") or {}
                nodes += [node for node in page.get("nodes") or [] if isinstance(node, dict)]
                info = page.get("pageInfo") or {}
                after = info.get("endCursor") if info.get("hasNextPage") is True else None
                if not isinstance(after, str) or not after:
                    break
            after = None
        for _ in range(WAITING_PAGES):
            data = self._data(site, token, _WAITING, {"team": team, "since": since, "after": after}, deadline)
            page = data.get("issues") or {}
            nodes += [node for node in page.get("nodes") or [] if isinstance(node, dict)]
            info = page.get("pageInfo") or {}
            after = info.get("endCursor") if info.get("hasNextPage") is True else None
            if not isinstance(after, str) or not after:
                break
        out, more = [], 1 if after else 0
        seen: set = set()
        for node in nodes:
            if node.get("id") in seen:
                continue
            seen.add(node.get("id"))
            state = node.get("state") if isinstance(node.get("state"), dict) else {}
            ref = node.get("identifier") if isinstance(node.get("identifier"), str) and _IDENT_RE.fullmatch(node["identifier"]) else None
            if not (isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])) or state.get("type") not in GROUPS or ref is None:
                continue
            if GROUPS[state["type"]] in ("completed", "cancelled"):
                continue
            held = {str(l.get("id")) for l in ((node.get("labels") or {}).get("nodes") or []) if isinstance(l, dict)}
            if held & ready or (app and ((node.get("delegate") or {}).get("id") if isinstance(node.get("delegate"), dict) else None) == app):
                continue
            if len(out) >= room:
                more += 1
                continue
            names = set()
            for label in ((node.get("labels") or {}).get("nodes") or []):
                if isinstance(label, dict) and isinstance(label.get("name"), str):
                    parent = (label.get("parent") or {}).get("name") if isinstance(label.get("parent"), dict) else None
                    names.add(f"{parent}:{label['name']}"[:100] if isinstance(parent, str) and parent else label["name"][:100])
            name = node.get("title") if isinstance(node.get("title"), str) else ""
            text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", node.get("description") if isinstance(node.get("description"), str) else "")
            number = node.get("number") if isinstance(node.get("number"), int) and not isinstance(node.get("number"), bool) else 0
            assignee = node.get("assignee") if isinstance(node.get("assignee"), dict) else None
            shown = " ".join(str((assignee or {}).get("displayName") or (assignee or {}).get("name") or "").split())[:80]
            creator = _role(node.get("creator"))
            out.append({
                "comments": _people_comments(node), "id": node["id"], "sequence_id": number, "ref": ref, "url": f"{site.web}/{site.workspace}/issue/{ref}",
                "name": name[:MAX_NAME_CHARS], "description": text[:WAITING_TEXT_CHARS], "truncated": len(text) > WAITING_TEXT_CHARS,
                "labels": sorted(names), "state": {"name": str(state.get("name") or "")[:100], "group": GROUPS[state["type"]]},
                "assignee": shown or None, "created_by": {"id": node["creator"]["id"], "name": creator[0], "role": creator[1],
                                                                   "app": node["creator"].get("app") is True} if creator else None,
                "created_at": node.get("createdAt") if isinstance(node.get("createdAt"), str) and len(node["createdAt"]) <= 40 else None,
                "updated_at": node.get("updatedAt") if isinstance(node.get("updatedAt"), str) and len(node["updatedAt"]) <= 40 else None,
            })
        return out, more

    def _add_labels(self, business, site, token, item: str, team: str, ready: str, repo: str, deadline, drop=()) -> str:
        """A founder's "go" (docs/linear.md, "Questions for the founders"):
        the ready label (a workspace label or the team's, found, never made)
        and, when the tick names one, the repository's (`repo` › `<name>` or
        `repo:<name>`, found, never made) added to the issue, and the labels
        `drop` names (`needs-founder`) taken off, in one change
        (`addedLabelIds`, `removedLabelIds`): no other label is touched.
        `ok`, `no_label` (the ready label is not there: nothing changes) or
        `failed`; a repository label that is not there is left out."""
        names = [n for n in (ready, f"repo:{repo}" if repo else "", repo, *drop) if n]
        data = self._data(site, token, _LABELS_NAMED, {"names": names}, deadline)
        found = [n for n in ((data.get("issueLabels") or {}).get("nodes") or []) if isinstance(n, dict) and isinstance(n.get("id"), str)
                 and not n.get("isGroup") and ((n.get("team") or {}).get("id") if isinstance(n.get("team"), dict) else None) in (None, team)]

        def first(test):
            return next((n["id"] for n in sorted(found, key=lambda n: (n.get("team") is not None, n["id"])) if test(n)), None)

        ready_id = first(lambda n: str(n.get("name") or "").casefold() == ready.casefold() and not n.get("parent"))
        if ready_id is None:
            return "no_label"
        wanted = [ready_id]
        if repo:
            repo_id = first(lambda n: str(n.get("name") or "").casefold() == f"repo:{repo}".casefold()
                            or (str(n.get("name") or "").casefold() == repo.casefold()
                                and str(((n.get("parent") or {}) if isinstance(n.get("parent"), dict) else {}).get("name") or "").casefold() == "repo"))
            if repo_id:
                wanted.append(repo_id)
        dropped = {name.casefold() for name in drop}
        removed = sorted({n["id"] for n in found if str(n.get("name") or "").casefold() in dropped and n["id"] not in wanted})
        data, errors = self._ask(site, token, _LABELS_CHANGE, {"id": item, "input": {"addedLabelIds": wanted, **({"removedLabelIds": removed} if removed else {})}},
                                 deadline)
        if errors or (data.get("issueUpdate") or {}).get("success") is not True:
            return "failed"
        return "ok"

    @staticmethod
    def _who(actor, at) -> dict | None:
        who = _role(actor)
        if who is None:
            return None
        return {"id": actor["id"], "name": who[0], "role": who[1], "bot": actor.get("app") is True,
                "at": at if isinstance(at, str) and len(at) <= 40 else None}

    def _item(self, site, token, node: dict, ready: set, deadline, app: str | None = None) -> dict:
        data = self._data(site, token, _HISTORY, {"id": node["id"]}, deadline)
        actor, at = None, None
        delegated = bool(app) and ((node.get("delegate") or {}).get("id") if isinstance(node.get("delegate"), dict) else None) == app
        delegator: dict | None = None
        entries = (((data.get("issue") or {}).get("history") or {}).get("nodes") or [])
        dated = [(_time(e.get("createdAt")) or 0.0, e) for e in entries if isinstance(e, dict)]
        for _when, entry in sorted(dated, key=lambda pair: pair[0]):
            added = entry.get("addedLabelIds")
            if isinstance(added, list) and ready & {str(i) for i in added} and isinstance(entry.get("actor"), dict):
                actor, at = entry["actor"], entry.get("createdAt")
            to = entry.get("toDelegate") if isinstance(entry.get("toDelegate"), dict) else {}
            if delegated and to.get("id") == app:
                # The newest delegation to the app. One without a user (an
                # integration, an automation) is nobody's: never a start.
                delegator = {"actor": entry.get("actor") if isinstance(entry.get("actor"), dict) else None, "at": entry.get("createdAt")}
        updated = _time(node.get("updatedAt"))
        quiet = updated is not None and self._clock() - updated > HISTORY_LAG_SECONDS
        if actor is None and isinstance(node.get("creator"), dict) and quiet and ready:
            # No history entry ever added the label, and Linear has had time
            # to write one: it was on when the issue was made.
            actor, at = node["creator"], node.get("createdAt")
        if delegated and delegator is None and isinstance(node.get("creator"), dict) and quiet:
            delegator = {"actor": node["creator"], "at": node.get("createdAt")}
        ready_by = self._who(actor, at)
        assigned_by = None
        if delegator is not None:
            assigned_by = self._who(delegator["actor"], delegator["at"]) or {
                "id": NOBODY, "name": "an integration", "role": 0, "bot": True,
                "at": delegator["at"] if isinstance(delegator["at"], str) and len(delegator["at"]) <= 40 else None}
            assigned_by["ghost"] = "ghosts"
        more = ((((data.get("issue") or {}).get("history") or {}).get("pageInfo") or {}).get("hasNextPage")) is not False
        written_by = _writers(node.get("creator"), [entry for _when, entry in sorted(dated, key=lambda pair: pair[0])], more)
        name = node.get("title") if isinstance(node.get("title"), str) else ""
        description = node.get("description") if isinstance(node.get("description"), str) else ""
        number = node.get("number") if isinstance(node.get("number"), int) and not isinstance(node.get("number"), bool) else 0
        names = set()
        for label in ((node.get("labels") or {}).get("nodes") or []):
            if isinstance(label, dict) and isinstance(label.get("name"), str):
                parent = (label.get("parent") or {}).get("name") if isinstance(label.get("parent"), dict) else None
                names.add(f"{parent}:{label['name']}"[:100] if isinstance(parent, str) and parent else label["name"][:100])
        state = node["state"]
        priority = node.get("priority") if isinstance(node.get("priority"), int) and not isinstance(node.get("priority"), bool) else None
        return {
            "id": node["id"], "sequence_id": number, "name": name[:MAX_NAME_CHARS], "description": description[:MAX_DESCRIPTION_CHARS],
            "truncated": len(description) > MAX_DESCRIPTION_CHARS or len(name) > MAX_NAME_CHARS, "labels": sorted(names),
            "state": {"name": str(state.get("name") or "")[:100], "group": GROUPS[state["type"]]},
            "created_at": node.get("createdAt") if isinstance(node.get("createdAt"), str) else None, "ready_by": ready_by,
            # For the tick's order (agentlib/workorder.py): when it is due, and what its people marked it.
            "priority": INDEX_PRIORITY.get(priority, "none"), "due": _day(node.get("dueDate")),
            "assignees": [{"id": app, "ghost": "ghosts", "bot": True}] if delegated else [], "assigned_by": assigned_by, "written_by": written_by,
        }

    # --------------------------------------------------------- snapshot

    @staticmethod
    def _plain(value) -> tuple:
        text = value if isinstance(value, str) else ""
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
        return text[:SNAPSHOT_TEXT_CHARS], len(text) > SNAPSHOT_TEXT_CHARS

    def meeting(self, business: str, teams: tuple, documents: str, date: str = "") -> dict | None:
        """A call's record, read only (docs/meetings.md): the document of the
        meetings project (`documents`) whose title holds `date` (or, with no
        date, the newest one whose title holds any date), its content whole
        up to MEETING_CHARS. None when there is none or no meetings project
        is configured. Raises LinearError."""
        if not documents:
            return None
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        self._teams(business, site, token, tuple(teams), deadline)  # checks the workspace before anything is read
        data = self._data(site, token, _MEETING, {"project": documents, "title": date or "20", "first": 20}, deadline)
        candidates = []
        for node in ((data.get("documents") or {}).get("nodes") or []):
            title = node.get("title") if isinstance(node, dict) and isinstance(node.get("title"), str) else ""
            days = [m.group(0) for m in _MEETING_DATE_RE.finditer(title)]
            if not days or (date and date not in days) or not isinstance(node.get("id"), str):
                continue
            candidates.append((date or max(days), str(node.get("updatedAt") or ""), node))
        if not candidates:
            return None
        day, updated, node = max(candidates, key=lambda c: (c[0], c[1]))
        text = node.get("content") if isinstance(node.get("content"), str) else ""
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
        url = node.get("url") if isinstance(node.get("url"), str) and _URL_RE.fullmatch(node["url"]) else None
        return {"date": day, "title": node["title"][:MAX_NAME_CHARS], "ref": None, "url": url, "updated_at": updated[:40] or None,
                "text": text[:MEETING_CHARS], "truncated": len(text) > MEETING_CHARS}

    def index(self, business: str, teams: tuple, policy: dict, now: float | None = None) -> dict:
        """For the session store's tracker projection (docs/sessions.md, "The
        tracker"), read only and metadata only, in the shape of broker.py
        `PlaneDesk.index`: per team its issues (open, and changed in the last
        INDEX_CLOSED_DAYS), at most INDEX_ITEMS in all, and its cycles.

        Under the business's privacy rule (docs/hub.md; `policy`: `titles`
        and `trusted`, the hub's): an issue's own title and labels only when
        its author is trusted (a listed user, or the identity the broker acts
        as) or `titles` is `tracker`; otherwise the neutral title
        `Linear ENG-123` and no labels. Its address is always rebuilt from
        its reference, never Linear's own (whose path carries the title).
        Never a description, a comment or an address of anyone. Raises
        LinearError."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        known = self._teams(business, site, token, tuple(teams), deadline)
        team_names = self._team_lookup(business, site, token, tuple(teams), deadline)[2]
        since = (self._clock() if now is None else now) - INDEX_CLOSED_DAYS * 86400
        since_text = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        trusted, tracker_titles = set(policy.get("trusted") or ()), policy.get("titles") == "tracker"
        out, left = [], INDEX_ITEMS
        for key in teams:
            team = known.get(key)
            entry = {"identifier": key, "id": team, "items": [], "cycles": [], "modules": [], "intake": [], "complete": True}
            out.append(entry)
            if team is None:
                continue
            if team_names.get(key):
                entry["name"] = team_names[key]
            # The line of the team's issues that no Linear project holds: the
            # team itself, as one more module named with its display name, so
            # that line reads as a name too (a work session's `project` is the
            # team's id, the same key).
            entry["modules"].append({"module": team, "name": team_names.get(key) or key, "status": None, "start": None, "target": None,
                                     "total": None, "done": None, "lead": None})
            cycles, projects = set(), set()
            data = self._data(site, token, _INDEX_CYCLES, {"team": team}, deadline)
            for project in (((data.get("team") or {}).get("projects") or {}).get("nodes") or [])[:INDEX_MODULES]:
                if (not isinstance(project, dict) or not (isinstance(project.get("id"), str) and _UUID_RE.fullmatch(project["id"]))
                        or project.get("archivedAt")):
                    continue
                projects.add(project["id"])
                status = " ".join(str((project.get("status") or {}).get("name") or "").split()).lower().replace(" ", "-") \
                    if isinstance(project.get("status"), dict) else ""
                entry["modules"].append({"module": project["id"], "name": " ".join(str(project.get("name") or "").split())[:80] or "Project",
                                         "status": status if re.fullmatch(r"[a-z-]{1,20}", status) else None,
                                         "start": _day(project.get("startDate")), "target": _day(project.get("targetDate")),
                                         "total": None, "done": None, "lead": None})
            for cycle in (((data.get("team") or {}).get("cycles") or {}).get("nodes") or []):
                if not isinstance(cycle, dict) or not (isinstance(cycle.get("id"), str) and _UUID_RE.fullmatch(cycle["id"])) or cycle.get("archivedAt"):
                    continue
                cycles.add(cycle["id"])
                number = cycle.get("number") if isinstance(cycle.get("number"), int) and not isinstance(cycle.get("number"), bool) else None
                name = " ".join(str(cycle.get("name") or "").split())[:80] or (f"Cycle {number}" if number else "Cycle")
                entry["cycles"].append({"cycle": cycle["id"], "name": name, "start": _day(cycle.get("startsAt")), "end": _day(cycle.get("endsAt")),
                                        "total": None, "done": None})
            nodes, after, viewer = [], None, None
            for _ in range(INDEX_PAGES):
                data = self._data(site, token, _INDEX, {"team": team, "since": since_text, "after": after}, deadline)
                viewer = viewer or ((data.get("viewer") or {}).get("id") if isinstance(data.get("viewer"), dict) else None)
                page = data.get("issues") or {}
                nodes += [node for node in page.get("nodes") or [] if isinstance(node, dict)]
                info = page.get("pageInfo") or {}
                after = info.get("endCursor") if info.get("hasNextPage") is True else None
                if not isinstance(after, str) or not after:
                    break
            if after:
                entry["complete"] = False   # more than the pages hold: the store keeps what it has
            for node in nodes:
                state = node.get("state") if isinstance(node.get("state"), dict) else {}
                ref = node.get("identifier") if isinstance(node.get("identifier"), str) and _IDENT_RE.fullmatch(node["identifier"]) else None
                if not (isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])) or state.get("type") not in GROUPS or ref is None:
                    continue
                if left <= 0:
                    entry["complete"] = False
                    break
                left -= 1
                creator = (node.get("creator") or {}).get("id") if isinstance(node.get("creator"), dict) else None
                own = bool(creator) and (creator in trusted or creator == viewer)
                title = " ".join(str(node.get("title") or "").split())[:INDEX_TITLE_CHARS] if (own or tracker_titles) else ""
                assignee = node.get("assignee") if isinstance(node.get("assignee"), dict) else None
                who = []
                if assignee and assignee.get("id") == viewer:
                    who.append({"kind": "ghost", "ghost": None, "name": None})
                elif assignee:
                    shown = " ".join(str(assignee.get("displayName") or assignee.get("name") or "").split())[:80]
                    if shown:
                        who.append({"kind": "person", "ghost": None, "name": shown})
                priority = node.get("priority") if isinstance(node.get("priority"), int) and not isinstance(node.get("priority"), bool) else None
                cycle = (node.get("cycle") or {}).get("id") if isinstance(node.get("cycle"), dict) else None
                project = (node.get("project") or {}).get("id") if isinstance(node.get("project"), dict) else None
                labels = sorted({" ".join(str(l.get("name") or "").split())[:50] for l in ((node.get("labels") or {}).get("nodes") or [])
                                 if isinstance(l, dict) and l.get("name")})[:10] if own else []
                entry["items"].append({
                    "item": node["id"], "ref": ref, "url": f"{site.web}/{site.workspace}/issue/{ref}", "title": title or f"Linear {ref}",
                    "state": " ".join(str(state.get("name") or "").split())[:60], "group": GROUPS[state["type"]],
                    "priority": INDEX_PRIORITY.get(priority), "assignees": who, "due": _day(node.get("dueDate")), "start": None, "filed": _day(node.get("createdAt")),
                    "cycle": cycle if cycle in cycles else None, "modules": [project] if project in projects else [team], "labels": labels,
                    "link_only": not (own or tracker_titles),
                })
        return {"schema": 1, "kind": "linear", "workspace": site.workspace, "web": site.web, "projects": out}

    def snapshot(self, business: str, teams: tuple, documents: str = "") -> dict:
        """For a scheduled job, read only: every open issue (not completed or
        cancelled) of these teams, the most recently changed first, at most
        SNAPSHOT_ITEMS in all (`more` counts the rest, `listed_all` is false
        for a team with more than SNAPSHOT_PAGES pages), and the issues closed
        in the last SNAPSHOT_CLOSED_DAYS (`closed`, the newest closed first,
        at most SNAPSHOT_CLOSED_ITEMS, `closed_more` the rest; no description),
        in the shape of broker.py `PlaneDesk.snapshot` (the description is
        Linear's Markdown, cut). With `documents`, the newest documents of the
        Linear project of that name (the meetings'), each with the first
        SNAPSHOT_TEXT_CHARS of its content. Raises LinearError."""
        from broker import snapshot_bounds
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        known = self._teams(business, site, token, tuple(teams), deadline)
        since = self._clock() - SNAPSHOT_CLOSED_DAYS * 86400
        since_text = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out, left, closed_all = [], SNAPSHOT_ITEMS, []
        for key in teams:
            team = known.get(key)
            entry = {"identifier": key, "id": team, "items": [], "more": 0, "listed_all": True, "closed": [], "closed_more": 0}
            out.append(entry)
            if team is not None:
                entry["catalog"] = self.catalog(business, site, token, team, deadline)
            if team is None:
                continue
            nodes, entry["listed_all"] = self._pages_read(site, token, _OPEN, {"team": team}, SNAPSHOT_PAGES, deadline)
            found = []
            for node in nodes:
                state = node.get("state") if isinstance(node.get("state"), dict) else {}
                if not (isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])) or state.get("type") not in GROUPS:
                    continue
                if GROUPS[state["type"]] in ("completed", "cancelled"):
                    continue
                found.append(((_time(node.get("updatedAt")) or 0.0), node, state))
            found.sort(key=lambda each: (-each[0], each[1]["id"]))
            for _when, node, state in found:
                if left <= 0:
                    entry["more"] += 1
                    continue
                left -= 1
                entry["items"].append(self._snapshot_item(node, state, None))
            closed, read_all = self._pages_read(site, token, _CLOSED, {"team": team, "since": since_text}, SNAPSHOT_CLOSED_PAGES, deadline)
            seen = set()
            for node in closed:
                state = node.get("state") if isinstance(node.get("state"), dict) else {}
                if (not (isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])) or node["id"] in seen
                        or GROUPS.get(state.get("type")) not in ("completed", "cancelled")):
                    continue
                seen.add(node["id"])
                at = node.get("completedAt") if state["type"] == "completed" else node.get("canceledAt")
                when = _time(at)
                if when is None or when < since:
                    continue
                closed_all.append((when, node["id"], entry, node, state, at))
            entry["closed_more"] += 0 if read_all else 1
        closed_all.sort(key=lambda each: (-each[0], each[1]))
        for number, (_when, _id, entry, node, state, at) in enumerate(closed_all):
            if number >= SNAPSHOT_CLOSED_ITEMS:
                entry["closed_more"] += 1
                continue
            item = self._snapshot_item(node, state, at)
            del item["text"], item["truncated"]
            entry["closed"].append(item)
        docs = []
        if documents:
            data = self._data(site, token, _DOCUMENTS, {"project": documents, "first": SNAPSHOT_DOCUMENTS}, deadline)
            for node in ((data.get("documents") or {}).get("nodes") or [])[:SNAPSHOT_DOCUMENTS]:
                if not isinstance(node, dict) or not (isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])):
                    continue
                text, cut = self._plain(node.get("content"))
                docs.append({"title": str(node.get("title") or "")[:MAX_NAME_CHARS],
                             "url": node.get("url") if isinstance(node.get("url"), str) and _URL_RE.fullmatch(node["url"]) else None,
                             "updated_at": node.get("updatedAt") if isinstance(node.get("updatedAt"), str) and len(node["updatedAt"]) <= 40 else None,
                             "text": text, "truncated": cut})
        return {"schema": 1, "kind": "linear", "workspace": site.workspace, "web": site.web, "projects": out, "documents": docs, "documents_note": "",
                "bounds": snapshot_bounds(since)}

    def _pages_read(self, site, token, query: str, variables: dict, pages: int, deadline) -> tuple:
        """The nodes of a paginated `issues` query, at most `pages` pages, and
        whether every page was read."""
        nodes, after = [], None
        for _ in range(pages):
            data = self._data(site, token, query, {**variables, "after": after}, deadline)
            page = data.get("issues") or {}
            nodes += [node for node in page.get("nodes") or [] if isinstance(node, dict)]
            info = page.get("pageInfo") or {}
            after = info.get("endCursor") if info.get("hasNextPage") is True else None
            if not isinstance(after, str) or not after:
                return nodes, True
        return nodes, False

    def _snapshot_item(self, node: dict, state: dict, closed_at) -> dict:
        """One issue as a snapshot lists it (`snapshot`)."""
        labels = set()
        for label in ((node.get("labels") or {}).get("nodes") or []):
            if isinstance(label, dict) and isinstance(label.get("name"), str):
                parent = (label.get("parent") or {}).get("name") if isinstance(label.get("parent"), dict) else None
                labels.add(f"{parent}:{label['name']}"[:100] if isinstance(parent, str) and parent else label["name"][:100])
        who = node.get("assignee") if isinstance(node.get("assignee"), dict) else None
        name = (who.get("displayName") or who.get("name")) if who else None
        text, cut = self._plain(node.get("description"))
        return {
            "ref": node.get("identifier") if isinstance(node.get("identifier"), str) and _IDENT_RE.fullmatch(node["identifier"]) else None,
            "url": node.get("url") if isinstance(node.get("url"), str) and _URL_RE.fullmatch(node["url"]) else None,
            "title": str(node.get("title") or "")[:MAX_NAME_CHARS], "state": str(state.get("name") or "")[:100], "group": GROUPS[state["type"]],
            "assignees": [name[:100]] if isinstance(name, str) and name else [], "labels": sorted(labels)[:20],
            "updated_at": node.get("updatedAt") if isinstance(node.get("updatedAt"), str) and len(node["updatedAt"]) <= 40 else None,
            "closed_at": closed_at if isinstance(closed_at, str) and len(closed_at) <= 40 else None,
            "text": text, "truncated": cut,
            # The issue's id: one the system made is derived from the
            # workspace and its key (`issue_id`), so the tick can tell
            # it by its key however it was renamed or rewritten.
            "id": node["id"] if isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"]) else None,
            # The system's key, from the line it ends what it writes with
            # (`doc_markdown`): one closed since a call is known by it.
            "key": key_line(node.get("description")),
        }

    # ----------------------------------------------------------- mirror

    def mirror_meta(self, business: str, ids: list) -> dict:
        """For the tracker hub's mirror (docs/hub.md): these issues by id, as
        {"viewer": the id the broker acts as, "issues": {id: {ref, title,
        description, priority, url, creator, group, archived}}}. An id Linear
        does not answer is absent (deleted, or never there). Read only.
        Raises LinearError."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        data = self._data(site, token, _MIRROR, {"ids": [i for i in ids if isinstance(i, str) and _UUID_RE.fullmatch(i)][:50]}, deadline)
        viewer = (data.get("viewer") or {}).get("id") if isinstance(data.get("viewer"), dict) else None
        out = {}
        for node in ((data.get("issues") or {}).get("nodes") or []):
            if not isinstance(node, dict) or not (isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])):
                continue
            state = node.get("state") if isinstance(node.get("state"), dict) else {}
            creator = node.get("creator") if isinstance(node.get("creator"), dict) else {}
            priority = node.get("priority") if isinstance(node.get("priority"), int) and not isinstance(node.get("priority"), bool) else None
            out[node["id"]] = {
                "ref": node.get("identifier") if isinstance(node.get("identifier"), str) and _IDENT_RE.fullmatch(node["identifier"]) else None,
                "title": str(node.get("title") or "")[:MAX_NAME_CHARS], "description": str(node.get("description") or "")[:20000],
                "priority": priority, "url": node.get("url") if isinstance(node.get("url"), str) and _URL_RE.fullmatch(node["url"]) else None,
                "creator": creator.get("id") if isinstance(creator.get("id"), str) else None, "group": GROUPS.get(state.get("type")),
                "archived": node.get("archivedAt") is not None,
            }
        return {"viewer": viewer if isinstance(viewer, str) else None, "issues": out}

    def describe(self, business: str, team: str, item: str, ref: str) -> tuple | None:
        """(text, truncated): one issue's description, read now for VECTOR's
        seat (seatreads.py), or None when the team has no such issue. Never a
        comment or a person. Raises LinearError."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        team_id = self._teams(business, site, token, (team,), deadline).get(team)
        if team_id is None:
            return None
        nodes = (self._data(site, token, _DESCRIBE, {"id": item, "team": team_id}, deadline).get("issues") or {}).get("nodes") or []
        node = next((n for n in nodes if isinstance(n, dict) and n.get("id") == item), None)
        if node is None:
            return None
        text = node.get("description") if isinstance(node.get("description"), str) else ""
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
        return text[:MAX_DESCRIPTION_CHARS], len(text) > MAX_DESCRIPTION_CHARS

    # ---------------------------------------------------------- updates

    def delivered(self, business: str, item: str, key: str) -> bool:
        now = self._clock()
        with self._lock:
            return now - self._delivered.get(business, {}).get((item, key), -math.inf) < DELIVERED_SECONDS

    def _remember(self, business: str, item: str, key: str) -> None:
        now = self._clock()
        with self._lock:
            held = self._delivered.setdefault(business, {})
            if len(held) >= MAX_DELIVERED:
                for old in [k for k, at in held.items() if now - at >= DELIVERED_SECONDS] or sorted(held, key=held.get)[:len(held) // 10 + 1]:
                    del held[old]
            held[(item, key)] = now

    def _state_id(self, business, site, token, team: str, wanted: str, deadline) -> str | None:
        states = self._states(business, site, token, team, deadline)
        if wanted.startswith("group:"):
            found = sorted((s["position"], state_id) for state_id, s in states.items() if s["group"] == wanted[6:])
            return found[0][1] if found else None
        return next((state_id for state_id, s in states.items() if s["name"].casefold() == wanted.casefold()), None)

    def updates(self, business: str, updates: list) -> list:
        """Each update (broker.py `parse_plane_updates` shaped it; `project`
        is the team's id), in order: the comment first, with the id
        `comment_id` gives its item and key, so Linear itself refuses one it
        already has (`present`, and nothing else is done for it); then, only
        after a comment that is new, its links (attachments; Linear keeps one
        per address) and its state. `present` without any call when this
        process knows Linear has it. Results as for Plane."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        results = []
        try:
            token = self.credential(business, site, deadline)
            self._teams(business, site, token, (), deadline)
            # A team named by its key (a card's close: `ENG` of ENG-3), as its id.
            keys = tuple(sorted({u["project"] for u in updates if _TEAM_KEY_RE.fullmatch(u["project"] or "")}))
            named = self._teams(business, site, token, keys, deadline) if keys else {}
        except LinearError as error:
            if error.reason == "no_token":
                raise
            return [{"item": u["item"], "key": u["key"], "result": "failed", "why": error.reason[:60]} for u in updates]
        for update in updates:
            item, key = update["item"], update["key"]
            team = named.get(update["project"]) if _TEAM_KEY_RE.fullmatch(update["project"] or "") else update["project"]
            result = {"item": item, "key": key}
            results.append(result)
            if team is None:
                result.update(result="failed", why="unknown_team")
                continue
            if self.delivered(business, item, key):
                result.update(result="present", why="known")
                continue
            ident = comment_id(item, key)
            try:
                data, errors = self._ask(site, token, _COMMENT, {"id": ident}, deadline)
                if (data.get("comment") or {}).get("id") == ident:
                    self._remember(business, item, key)
                    result.update(result="present", why="linear_has_it")
                    continue
                if errors and not _not_found(errors):
                    result.update(result="failed", why="comment_lookup")
                    continue
                if update.get("replace"):
                    # The lead's question asked again (docs/linear.md, "A comment edited in place"):
                    # its earlier comment on the issue says the new words, never a second comment.
                    edited = self._replace_comment(site, token, item, update["replace"], comment_markdown(update["text"], update["links"]), deadline)
                    if edited is not None:
                        if edited in ("edited", "present"):
                            self._remember(business, item, key)
                        result.update(result=edited, why={"edited": "edited_in_place", "present": "linear_has_it"}.get(edited, "comment_edit"))
                        continue
                data, errors = self._ask(site, token, _COMMENT_CREATE,
                                         {"input": {"id": ident, "issueId": item, "body": comment_markdown(update["text"], update["links"])}}, deadline)
                if errors and _already(errors):
                    self._remember(business, item, key)
                    result.update(result="present", why="linear_has_it")
                    continue
                if errors or (data.get("commentCreate") or {}).get("success") is not True:
                    result.update(result="failed", why="comment_refused")
                    continue
                self._remember(business, item, key)
                result.update(result="posted", why="ok", links="ok", state="none")
                for link in update["links"]:
                    data, errors = self._ask(site, token, _LINK, {"input": {"issueId": item, "url": link["url"], "title": link["title"]}}, deadline)
                    if errors or (data.get("attachmentCreate") or {}).get("success") is not True:
                        result["links"] = "failed"
                if update["state"]:
                    state_id = self._state_id(business, site, token, team, update["state"], deadline)
                    if state_id is None:
                        result["state"] = "unknown_state"
                    else:
                        data, errors = self._ask(site, token, _STATE, {"id": item, "input": {"stateId": state_id}}, deadline)
                        result["state"] = "ok" if not errors and (data.get("issueUpdate") or {}).get("success") is True else "failed"
                if update.get("assignee"):
                    result["assignee"] = self._reassign(business, site, token, item, update["assignee"], deadline)
                if update.get("ready"):
                    # A founder's "go" on a question (docs/linear.md, "Questions for the founders").
                    result["ready"] = self._add_labels(business, site, token, item, team, update["ready"], update.get("repo") or "", deadline,
                                                       update.get("drop") or ())
            except LinearError as error:
                result.update(result="failed", why=error.reason[:60])
        # The labels an update takes off (`unlabel`: the `reask` label), once its comment is on the issue.
        for update, result in zip(updates, results):
            if update.get("unlabel") and result.get("result") in ("posted", "edited", "present"):
                try:
                    result["unlabel"] = self._remove_labels(site, token, update["item"], named.get(update["project"], update["project"]),
                                                           update["unlabel"], deadline)
                except LinearError:
                    result["unlabel"] = "failed"
            # The item's title, once its comment is on it (docs/lead.md, "The item's title").
            if update.get("title") and result.get("result") in ("posted", "present"):
                try:
                    data, errors = self._ask(site, token, _TITLE, {"id": update["item"], "input": {"title": update["title"]}}, deadline)
                    result["title"] = "ok" if not errors and (data.get("issueUpdate") or {}).get("success") is True else "failed"
                except LinearError:
                    result["title"] = "failed"
        return results

    def _remove_labels(self, site, token, item: str, team: str, names, deadline) -> str:
        """These labels (by name, case aside: the workspace's or the team's)
        taken off the issue in one change, every other label kept: `ok`,
        `unchanged` (none of them is there or exists) or `failed`."""
        data, errors = self._ask(site, token, _LABELS_NAMED, {"names": list(names)}, deadline)
        if errors:
            return "failed"
        wanted = {name.casefold() for name in names}
        ids = sorted({label["id"] for label in ((data.get("issueLabels") or {}).get("nodes") or []) if isinstance(label, dict)
                      and isinstance(label.get("id"), str) and str(label.get("name") or "").casefold() in wanted
                      and ((label.get("team") or {}).get("id") if isinstance(label.get("team"), dict) else None) in (None, team)})
        if not ids:
            return "unchanged"
        data, errors = self._ask(site, token, _LABELS_CHANGE, {"id": item, "input": {"removedLabelIds": ids}}, deadline)
        return "ok" if not errors and (data.get("issueUpdate") or {}).get("success") is True else "failed"

    def _replace_comment(self, site, token, item: str, family: str, body: str, deadline) -> str | None:
        """The issue's earlier comment of this family, the newest one the
        app wrote whose words start as the family's do (`REPLACE_FAMILIES`),
        edited to `body`: `edited`, `present` (it already says this),
        `failed`, or None when the issue has none (a new comment is made)."""
        data, errors = self._ask(site, token, _ISSUE_COMMENTS, {"id": item}, deadline)
        if errors:
            return "failed"
        start = _unescaped(REPLACE_FAMILIES[family])
        nodes = ((((data.get("issue") or {}).get("comments") or {}).get("nodes")) or []) if isinstance(data.get("issue"), dict) else []
        ours = [node for node in nodes if isinstance(node, dict) and isinstance(node.get("id"), str) and isinstance(node.get("body"), str)
                and (node.get("user") or {}).get("app") is True and _unescaped(node["body"]).startswith(start)]
        if not ours:
            return None
        newest = max(ours, key=lambda node: str(node.get("createdAt") or ""))
        if newest["body"].strip() == body.strip():
            return "present"
        data, errors = self._ask(site, token, _COMMENT_UPDATE, {"id": newest["id"], "input": {"body": body}}, deadline)
        return "edited" if not errors and (data.get("commentUpdate") or {}).get("success") is True else "failed"

    def _reassign(self, business, site, token, item: str, assignee: str, deadline) -> str:
        """`app`: the app as the issue's delegate (a ghost picked it up).
        A user's id: the issue goes back to that user, an active member (not
        a guest, not an app), as its assignee, and the app stops being its
        delegate. `ok`, `unknown_member`, `not_assignable` or `failed`."""
        if assignee == "app":
            app = self.app_id(business, site, token, deadline)
            if app is None:
                return "not_assignable"
            update = {"delegateId": app}
        else:
            if (self._users(business, site, token, deadline).get(assignee) or {}).get("role", 0) < ROLE_MEMBER:
                return "unknown_member"
            update = {"assigneeId": assignee}
            if self.app_id(business, site, token, deadline):
                update["delegateId"] = None
        data, errors = self._ask(site, token, _DELEGATE, {"id": item, "input": update}, deadline)
        return "ok" if not errors and (data.get("issueUpdate") or {}).get("success") is True else "failed"

    # ----------------------------------------------------------- create

    def _users(self, business, site, token, deadline) -> dict:
        def make():
            data = self._data(site, token, _USERS, {"first": 250}, deadline)
            found = {}
            for node in ((data.get("users") or {}).get("nodes") or []):
                who = _role(node)
                if who is not None:
                    found[node["id"]] = {"name": who[0], "role": who[1]}
            return found
        return self._cached((business, "users"), make)

    def _assignee(self, business, site, token, name: str, deadline) -> str | None:
        """The active member (not a guest, not an app) with this display name."""
        users = self._users(business, site, token, deadline)
        found = [user for user, held in users.items() if held["name"].casefold() == name.casefold() and held["role"] >= ROLE_MEMBER]
        return found[0] if len(found) == 1 else None

    def _label_id(self, business, site, token, team: str, name: str, deadline) -> str | None:
        """The label of this name the team may use (its own or the
        workspace's). A system label (SYSTEM_LABEL_RE) is made in the team
        when there is none; any other is only found, by its catalog name
        (`<group>:<name>` for a label in a group). Only names broker.py
        `parse_create_request` let through reach here."""
        if not SYSTEM_LABEL_RE.fullmatch(name):
            rows = self._catalog_rows(business, site, token, team, deadline)["labels"]
            return next((row["id"] for row in rows if row["name"].casefold() == name.casefold()), None)
        found = [label_id for label_id, owner in self._labels(business, site, token, name, deadline) if owner in (None, team)]
        if found:
            return sorted(found)[0]
        data, errors = self._ask(site, token, _LABEL_CREATE, {"input": {"name": name, "teamId": team}}, deadline)
        made = ((data.get("issueLabelCreate") or {}).get("issueLabel") or {}).get("id")
        with self._lock:
            self._cache.pop((business, "labels", name.casefold()), None)
        return made if not errors and isinstance(made, str) and _UUID_RE.fullmatch(made) else None

    def _fields(self, business, site, token, team: str, fields: dict, given: dict, deadline) -> dict:
        """A created issue's optional fields onto Linear's IssueCreateInput:
        `projectId` (the catalog's module), `cycleId` (current or next),
        `estimate` (a value of the team's scale), `parentId` (an issue by
        its identifier, in this team), `dueDate`, `priority` (Linear's number). What became of each: ok or
        unknown, never guessed."""
        from broker import catalog_cycles

        rows, said = self._catalog_rows(business, site, token, team, deadline), {}
        if "module" in fields:
            found = next((m["id"] for m in rows["modules"] if m["name"].casefold() == fields["module"].casefold()), None)
            said["module"] = "ok" if found else "unknown"
            if found:
                given["projectId"] = found
        if "cycle" in fields:
            today = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
            found = next((c["id"] for c in catalog_cycles(rows["cycles"], today) if c["when"] == fields["cycle"]), None)
            said["cycle"] = "ok" if found else "unknown"
            if found:
                given["cycleId"] = found
        if "estimate" in fields:
            ok = fields["estimate"] in rows["estimates"]
            said["estimate"] = "ok" if ok else "unknown"
            if ok:
                given["estimate"] = int(fields["estimate"])
        if "parent" in fields:
            data, errors = self._ask(site, token, """query GhostParent($id: String!) { issue(id: $id) { id identifier team { id } } }""",
                                     {"id": fields["parent"]}, deadline)
            node = data.get("issue") if isinstance(data.get("issue"), dict) else None
            ok = (not errors and node is not None and isinstance(node.get("id"), str) and _UUID_RE.fullmatch(node["id"])
                  and (node.get("team") or {}).get("id") == team)
            said["parent"] = "ok" if ok else "unknown"
            if ok:
                given["parentId"] = node["id"]
        if "due" in fields:
            given["dueDate"], said["due"] = fields["due"], "ok"
        if fields.get("priority") in LINEAR_PRIORITY:
            given["priority"], said["priority"] = LINEAR_PRIORITY[fields["priority"]], "ok"
        return said

    def _lookup(self, site, token, ident: str, deadline) -> dict | None:
        """The issue with this id, or None when Linear has none."""
        data, errors = self._ask(site, token, _ISSUE, {"id": ident}, deadline)
        node = data.get("issue") if isinstance(data.get("issue"), dict) else None
        if node and node.get("id") == ident:
            return node
        if errors and not _not_found(errors):
            raise LinearError("issue_lookup", 200)
        return None

    @staticmethod
    def _shown(result: dict, node: dict, word: str, why: str) -> None:
        identifier = node.get("identifier") if isinstance(node.get("identifier"), str) and _IDENTIFIER_RE.fullmatch(node["identifier"]) else None
        url = node.get("url") if isinstance(node.get("url"), str) and _ISSUE_URL_RE.fullmatch(node["url"]) else None
        result.update(result=word, why=why, id=node["id"], ref=identifier, url=url)
        if word == "present":
            result.update(assignee="none", labels="none")

    def create(self, business: str, items: list, allowance: int) -> list:
        """Each item (broker.py `parse_create_request` shaped it; `project`
        is a team's key), in order: first asked for by the id `issue_id`
        gives its key (`present` when Linear has it, and nothing more is
        done); else an issue in that team with that id (Linear refuses a
        second one), its labels (made in the team when missing), the active
        member of that display name as its assignee (or none, said in the
        result), its description escaped, then its link as an attachment.
        At most `allowance` are created; the rest are `refused` (`daily_cap`).
        Raises LinearError when there is no credential, or it is another
        workspace's; results as for Plane."""
        site = self.sites[business]
        deadline = self._monotonic() + DEADLINE_SECONDS
        token = self.credential(business, site, deadline)
        teams = self._teams(business, site, token, tuple(sorted({item["project"] for item in items})), deadline)
        results = []
        for item in items:
            result = {"key": item["key"], "result": "failed", "why": "", "id": None, "ref": None, "url": None, "assignee": "none", "labels": "ok",
                      "link": "none"}
            results.append(result)
            team = teams.get(item["project"])
            if team is None:
                result["why"] = "unknown_team"
                continue
            ident = issue_id(site.workspace, item["key"])
            try:
                held = self._lookup(site, token, ident, deadline)
                if held is not None:
                    self._shown(result, held, "present", "linear_has_it")
                    continue
                if allowance <= 0:
                    result.update(result="refused", why="daily_cap")
                    continue
                labels = [self._label_id(business, site, token, team, name, deadline) for name in item["labels"]]
                missing = [name for name, label in zip(item["labels"], labels) if label is None]
                if missing:
                    result["labels"] = "failed" if any(SYSTEM_LABEL_RE.fullmatch(name) for name in missing) else "unknown"
                given = {"id": ident, "teamId": team, "title": item["title"][:MAX_NAME_CHARS], "labelIds": [label for label in labels if label]}
                fields = item.get("fields") or {}
                if fields:
                    result["fields"] = self._fields(business, site, token, team, fields, given, deadline)
                if item.get("doc"):
                    given["description"] = doc_markdown(item["doc"], item["key"])
                elif item["text"].strip():
                    given["description"] = comment_markdown(item["text"], [])
                if item["assignee"]:
                    user = self._assignee(business, site, token, item["assignee"], deadline)
                    result["assignee"] = "ok" if user else "unknown"
                    if user:
                        given["assigneeId"] = user
                data, errors = self._ask(site, token, _ISSUE_CREATE, {"input": given}, deadline)
                made = (data.get("issueCreate") or {}).get("issue") if isinstance(data.get("issueCreate"), dict) else None
                if errors and _already(errors):
                    held = self._lookup(site, token, ident, deadline)
                    if held is not None:
                        self._shown(result, held, "present", "linear_has_it")
                    else:
                        result["why"] = "create_conflict"
                    continue
                if errors or (data.get("issueCreate") or {}).get("success") is not True or not isinstance(made, dict) or made.get("id") != ident:
                    result["why"] = "create_refused"
                    continue
                allowance -= 1
                self._shown(result, made, "created", "ok")
                if item["link"]:
                    data, errors = self._ask(site, token, _LINK, {"input": {"issueId": ident, "url": item["link"]["url"], "title": item["link"]["title"]}},
                                             deadline)
                    result["link"] = "ok" if not errors and (data.get("attachmentCreate") or {}).get("success") is True else "failed"
            except LinearError as error:
                result.update(result="failed", why=error.reason[:60])
        return results
