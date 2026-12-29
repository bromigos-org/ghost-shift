"""The ghosts' per-run tokens on the lab forge (docs/security.md, "The
forge's token"; lab-infra docs/forgejo.md, "The engine's door"; architecture
"Less GitHub, fewer waits", section 9.4, "Ghosts' identities"; control#2861).

A business whose events entry names its forge (`forge`, forgewake.py) and
turns its ghosts' work on there (`forge_work: true`, relay.py) has each
writer's run push its WIP and handoff branches to the forge instead of
GitHub. The run pushes as its own ghost's forge user (`ghost-<id>`, made
from ghosts/cast.json by the forge's ghosts Job), with a token that:

  * is minted for that run alone, the first time the lane's egress proxy
    resolves the run's grant (egress.py `start_forge`): POST
    /api/v1/users/ghost-<id>/tokens {"name", "scopes": ["write:repository"]}
    with basic auth as the forge's engine account
    (`<BROKER_FORGE_DIR>/<business>/{username,password}`, forgewake.py
    `account`);
  * is named `run-<grant's end, epoch seconds>-<run>.<attempt>-<8 hex>`, so
    it is unique and says when it is spent;
  * is held by the broker and the proxy only: the proxy adds it on the way
    to the forge's host, so a shell never holds it (egress.py);
  * is revoked when the run ends (DELETE /api/v1/users/ghost-<id>/tokens/
    <name>, from the run's last step through the media port), and any of
    the user's run tokens whose end has passed is revoked after each new
    mint (`reap`), so one a restart forgot (tokens are kept in memory only)
    or a run that never said it ended is gone soon after its grant.

Which ghost a run is: its purpose's (WRITERS). Other purposes push nothing.

A repository that lives on the forge (homes.py) is read there too, never at
GitHub: its run gets a second token, `read:repository` for that one
repository alone (Forgejo's `repositories`; `reader_for`), and its push token
is made for the working copy alone. Both end with the run.

Standard library only.
"""

from __future__ import annotations

import base64
import datetime
import http.client
import json
import random
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import forgereads  # beside this file
import forgetags  # beside this file
import forgewake  # beside this file

__all__ = ["ForgeTokens", "WRITERS", "SCOPES", "WORK_SUFFIX", "user_for", "host_of", "branches", "work_repository", "NAME_RE", "read_checks", "CHECKS_ROUTE", "read_pull", "PULL_ROUTE",
           "read_pr", "PR_ROUTE", "PR_ACTIONS"]

# The ghost (ghosts/cast.json id) each writer's purpose runs as.
WRITERS = {"author": "builder", "author-gpt": "builder", "author-local": "builder"}
SCOPES = ["write:repository"]
READ_SCOPES = ["read:repository"]    # a moved repository's own copy: never a push
# The forge's working copy of `<owner>/<name>` is `<owner>-work/<name>`: a
# fork of the read mirror, which the forge's mirrors Job makes and keeps up
# with it (lab-infra helm/forgejo `work`, docs/forgejo.md "Working copies").
# The read mirror itself takes no push.
WORK_SUFFIX = forgewake.WORK_SUFFIX
TIMEOUT_SECONDS = 5
# A page of ten of the longest comments (forgewrites.py) fits; a longer answer fails closed.
MAX_ANSWER = 4 * 1024 * 1024
# A trusted job of work.yml asks for a commit's lab checks here (control#2863;
# docs/how-it-works.md, "The full suite before review").
CHECKS_ROUTE = "/v1/forge/checks"
MAX_CHECKS_BODY = 1024
MAX_CHECKS = 40
# And here it has an approved change's lab pull request opened and approved, as
# the two ghosts (`propose`; docs/merge-queue.md, "The lab forge's lane").
PULL_ROUTE = "/v1/forge/pull"
MAX_PULL_BODY = 320 * 1024       # the longest of each below, sent as UTF-8
MAX_PULL_TITLE, MAX_PULL_TEXT, MAX_PULL_REVIEW = 255, 60000, 8000
WRITER, REVIEWER = "ghost-builder", "ghost-reviewer"
MAX_PULL_PAGES = 10
MAX_OPEN_PAGES = 40             # every open pull request of a repository, as far as 2,000
PULL_TIMEOUT_SECONDS = 20       # Forgejo works out the merge while it answers
_CONTEXT_RE = re.compile(r"Lab checks / (.{1,80}) \(push\)")
# The lab checks' workflows, both named "Lab checks" (docs/how-it-works.md, "The forge's checks"): on every push,
# and on a candidate's push too.
LAB_CHECKS_FILES = ("lab-checks.yml", "lab-candidate.yml")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_REPO_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
# What a request to the forge is about: one repository, or a ghost's tokens.
_OF_REPO_RE = re.compile(r"/repos/([A-Za-z0-9_][A-Za-z0-9_.-]{0,99})/([A-Za-z0-9_][A-Za-z0-9_.-]{0,99})(?=/|$)(/.*)?", re.DOTALL)
_WRITTEN_RE = re.compile(r"/(?:pulls|issues|labels|branches)(?:/|$)")
_MERGE_RE = re.compile(r"/pulls/[^/]*/(?:merge|update)(?:/|$)")
_ORG_LABELS_RE = re.compile(r"/orgs/([A-Za-z0-9_][A-Za-z0-9_.-]{0,99})/labels")
_TOKENS_RE = re.compile(r"/users/ghost-[a-z0-9-]{1,60}/tokens(?:/[A-Za-z0-9._-]{1,100})?")
MAX_LISTED = 50
NAME_RE = re.compile(r"run-([0-9]{1,12})-[0-9]{1,15}\.[0-9]{1,5}-[0-9a-f]{8}")
MAX_TOKEN_PAGES = 20
_TOKEN_RE = re.compile(r"[0-9a-f]{40}")
# The tick's Act asks here about a moved repository's pull requests (`open`, `close`, `land`; docs/forge-main.md):
# a repository whose main lives on the forge, `<owner>/<name>` there, its changes coming from `<owner>-work/<name>`.
PR_ROUTE = "/v1/forge/pr"
PR_ACTIONS = ("open", "close", "land", "drop", "again", "draft")
_AGAIN_LINE = "<!-- forge-again head={} -->"
# The branches `drop` may delete in a working copy with no pull request: the engine's own kinds (forgetokens.branches).
_DROP_RE = re.compile(r"(?:agent/issue-[0-9]{1,10}|wip/issue-[0-9]{1,10}/run-[0-9]{1,15}\.[0-9]{1,5})")
HOLD_LABELS = ("agent-stuck", "agent-gated-path")
# `draft`: the two kinds of file an owner changes by a choice or a yes, and the branches such a change comes from
# (agents scripts/agentlib/owndrafts.py). Only these, only in the business's control repository (broker.py `forge_pr`).
_DRAFT_RE = re.compile(r"(?:schedule-(?:edit|draft)/[a-z0-9][a-z0-9-]{0,80}|goals-draft/[0-9a-f]{8})")
_DRAFT_PATH_RE = re.compile(r"schedules/[a-z0-9][a-z0-9-]{0,48}\.md|goals\.md")
MAX_DRAFT_FILE = 64 * 1024
MAX_PR_BODY = 128 * 1024
MAX_PR_TEXT, MAX_PR_COMMENT, MAX_PR_NOTE = 60000, 8000, 2000
_BRANCH_RE = re.compile(r"(?!.*\.\.)(?!.*//)(?!/)(?!.*/$)(?!.*\.lock$)[A-Za-z0-9._/-]{1,200}")
_KEY_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_KEY_LINE = "<!-- forge-open key={} -->"
_KEY_FIND = re.compile(r"^<!-- forge-open key=([A-Za-z0-9._:-]{1,64}) -->$", re.M)
_USER_RE = re.compile(r"ghost-[a-z0-9-]{1,40}")


def user_for(purpose: str) -> str:
    """The forge user a purpose's run pushes as, or '' for none."""
    ghost = WRITERS.get(purpose, "")
    return f"ghost-{ghost.replace('_', '-')}" if ghost else ""


def reader_for(purpose: str) -> str:
    """The forge user a purpose's run reads its moved repository as."""
    return user_for(purpose) or REVIEWER


def host_of(url: str) -> str:
    """host:port of a forge's API address, as the proxy matches it."""
    return urllib.parse.urlsplit(url).netloc


def work_repository(repository: str) -> str:
    """The forge's working copy of a GitHub repository (`owner/name`):
    `<owner>-work/<name>`, where a run pushes; '' for anything else."""
    owner, _, name = str(repository or "").partition("/")
    return f"{owner}{WORK_SUFFIX}/{name}" if owner and name and "/" not in name else ""


def branches(issue: int, run_id: str, run_attempt: str) -> tuple:
    """(the run's WIP branch, the ticket's handoff branch) on the forge:
    `wip/issue-<N>/run-<run>.<attempt>`, kept every few minutes and only
    ever this run's; `agent/issue-<N>`, the ticket's work, never forced."""
    return f"wip/issue-{int(issue)}/run-{run_id}.{run_attempt}", f"agent/issue-{int(issue)}"


def _moment(value):
    """A time the forge gave, as one (its runs and jobs come in different zones: Forgejo's AsTime and AsLocalTime), or
    None when it cannot be read or has no zone."""
    try:
        at = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo is not None else None


def _pushed_ref(run: dict) -> str:
    """What the push that started a run moved, in full (a branch and a tag of one name share the run's `prettyref`)."""
    try:
        return str(json.loads(run["event_payload"])["ref"])
    except (KeyError, TypeError, ValueError):
        return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _http(method: str, url: str, headers: dict, body: bytes | None, timeout: float, most: int = MAX_ANSWER) -> tuple:
    """(status, the answer's bytes); raises OSError when there was no answer.
    No proxy, no redirects: the account goes to the forge and nowhere else."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(most + 1)
    except urllib.error.HTTPError as error:
        with error:
            try:
                return error.code, error.read(most + 1)
            except (OSError, ValueError, http.client.HTTPException) as cut:   # a refusal's answer cut short: no answer either
                raise OSError(type(cut).__name__) from None
    except (OSError, ValueError, http.client.HTTPException) as error:      # an answer cut short is no answer (IncompleteRead is no OSError)
        raise OSError(type(error).__name__) from None


class ForgeTokens:
    """Mints, revokes and reaps the run tokens of each business whose forge
    takes its ghosts' work (`urls`: business -> its forge's API)."""

    def __init__(self, urls: dict, forge_dir: str, http=_http, clock=time.time, repos: dict | None = None, home_of=None, say=None,
                 owners: dict | None = None, doors=()):
        self.urls, self.forge_dir, self.http, self.clock = dict(urls), forge_dir, http, clock
        self.fetch = forgereads.fetch
        self.doors = frozenset(doors)           # those that have the forge's API through a door and no git there (forgedoor.py)
        # (business, repository) -> "forge" when it lives there, as projects.yml says (homes.py). None: not asked.
        self.owners = {business: owner.lower() for business, owner in (owners or {}).items()}
        self.home_of, self.say = home_of, say or (lambda **_fields: None)
        # business -> the only repositories whose runs use the forge (relay.py
        # `forge_repos`, a canary); a business not here: all of them.
        self.repos = {b: frozenset(r.lower() for r in listed) for b, listed in (repos or {}).items()}
        # One write to a business's pull requests at a time (PR_ROUTE and `propose`): a key looked up and then made, a
        # branch found free and then deleted, are one step each, never two asks interleaved in this broker.
        self._writing = threading.Lock()

    def on(self, business: str, repository: str | None = None) -> bool:
        """The business's forge takes its ghosts' work; with `repository`,
        that repository's too: all of them unless `forge_work` lists some,
        and one that lives on the forge without being listed."""
        if business not in self.urls:
            return False
        return (repository is None or business not in self.repos or str(repository).lower() in self.repos[business]
                or (self.home_of is not None and self.home_of(business, str(repository)) == "forge"))

    def works(self, business: str, repository: str | None = None) -> bool:
        """`on`, and its runs clone and push there: not through a door."""
        return business not in self.doors and self.on(business, repository)

    def ours(self, business: str, repository: str) -> bool:
        """`on`, and the business's own organisation's."""
        return self.on(business, repository) and (business not in self.owners or repository.partition("/")[0].lower() == self.owners[business])

    def place(self, business: str, method: str, path: str, sudo: str = "") -> str:
        """Why the account isn't used for this request, or "". It is an
        admin's, so what it is for is held here, on the way every request
        takes: a repository that lives on the forge, by what the tick says
        of projects.yml's `home`; the working copy of one whose ghosts work
        there; and a ghost's tokens. Of a repository that lives elsewhere
        only whether the forge has it, which is how a move is seen. Written
        is only what the broker writes: pull requests, issues, labels and
        branches, never the repository itself (its name, its owner, a fork,
        its settings) and never a merge, which is the lane's. One write more,
        in the release account's name (`sudo`) alone: a new tag of a
        repository that lives on the forge (forgetags.py)."""
        if self.home_of is None:
            return ""
        path = path.split("?", 1)[0]
        if _TOKENS_RE.fullmatch(path):
            return ""
        if method == "GET" and (labels := _ORG_LABELS_RE.fullmatch(path)) and labels.group(1).lower() == self.owners.get(business):
            return ""
        found = _OF_REPO_RE.match(path)
        if found is None or forgereads.climbs(path):
            return "not_a_repository"
        repository, rest = f"{found.group(1)}/{found.group(2)}", found.group(3)
        if (method, rest, sudo) == ("POST", "/tags", forgetags.RELEASE) and self.ours(business, repository) and self.home_of(business, repository) == "forge":
            return ""
        if method != "GET" and (not _WRITTEN_RE.match(rest or "") or _MERGE_RE.match(rest)):
            return "not_written"
        if self.serves(business, repository) or (method == "GET" and not rest and self.ours(business, repository)):
            return ""
        return "not_at_home"

    def serves(self, business: str, repository: str) -> bool:
        """The account is used for this repository of the forge: it lives there, or is the working copy of one that does or
        whose ghosts work there."""
        if self.home_of is None:
            return True
        owner, _, name = repository.partition("/")
        if owner.lower().endswith(WORK_SUFFIX):
            whole = f"{owner[:-len(WORK_SUFFIX)]}/{name}"
            return self.ours(business, whole)
        return self.home_of(business, repository) == "forge"

    def _held(self, business: str, method: str, path: str, sudo: str = "") -> bool:
        why = self.place(business, method, path, sudo)
        if why:
            self.say(event="forge_account", decision="refused", reason=why, business=business, method=method, path=path.split("?", 1)[0][:200])
        return bool(why)

    def _send(self, business: str, method: str, path: str, data: dict | None = None, sudo: str = "", timeout: float = TIMEOUT_SECONDS) -> tuple:
        """(status, answer bytes) as the engine account, or as the ghost
        `sudo` (the account is an admin: Forgejo's `Sudo`); (0, b'') without
        the account, (-1, b'') when the forge did not answer, (-2, b'') for
        what the account isn't used for (`place`)."""
        if self._held(business, method, path, sudo):
            return -2, b""
        found = forgewake.account(self.forge_dir, business)
        if found is None:
            return 0, b""
        auth = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Accept": "application/json", "User-Agent": "agent-broker", **({"Sudo": sudo} if sudo else {})}
        body = None
        if data is not None:
            body = json.dumps(data, separators=(",", ":")).encode()
            headers["Content-Type"] = "application/json"
        try:
            return self.http(method, f"{self.urls[business]}/api/v1{path}", headers, body, timeout)
        except OSError:
            return -1, b""

    def version_tag(self, business: str, repository: str, branch: str, tag: str, commit: str) -> tuple:
        """A release's tag (forgetags.py `make`), as the release account; (None, "off") without the business's forge."""
        if business not in self.urls:
            return None, "off"
        return forgetags.make(lambda *ask: self._send(business, *ask), repository, branch, tag, commit)

    @staticmethod
    def _why(status: int) -> str:
        return {0: "no_account", -1: "away", -2: "not_at_home", 401: "refused", 403: "refused", 404: "no_user"}.get(status, f"forge_{status}")

    def mint(self, business: str, user: str, ends_at: float, run: str, only: str = "", scopes: list | None = None) -> tuple:
        """(token, its name, why): a new token for `user`, good until its
        grant ends; ('', '', why) when there is none. `only` (owner/name):
        the forge itself holds the token to that one repository."""
        if not self.works(business) or not _USER_RE.fullmatch(user or "") or not re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,5}", run or ""):
            return "", "", "off"
        if only and not self.serves(business, only):
            self.say(event="forge_account", decision="refused", reason="not_at_home", business=business, method="POST", path=f"a token for {only}"[:200])
            return "", "", "not_at_home"
        name = f"run-{int(ends_at)}-{run}-{secrets.token_hex(4)}"
        asked = {"name": name, "scopes": scopes or SCOPES}
        if only:
            owner, _, repo = only.partition("/")
            asked["repositories"] = [{"owner": owner, "name": repo}]
        status, raw = self._send(business, "POST", f"/users/{user}/tokens", asked)
        if status == -1:
            # No answer is not no token: one it made all the same is nobody's. (One it makes later still: its value went to
            # nobody, and `reap` takes it once the end in its name has passed.)
            self.revoke(business, user, name)
        if status != 201:
            return "", "", self._why(status)
        try:
            made = json.loads(raw)
            token = made.get("sha1")
            if only and ([r["full_name"].lower() for r in made["repositories"]] != [only.lower()] or sorted(made["scopes"]) != sorted(asked["scopes"])):
                token = None        # a forge that doesn't say it holds the token to that repository and that right: not one to hand out
        except (ValueError, AttributeError, KeyError, TypeError):
            token = None
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            # A token the answer did not show, or not as asked, cannot be used: take it back.
            self.revoke(business, user, name)
            return "", "", "forge_answer"
        return token, name, "minted"

    def revoke(self, business: str, user: str, name: str) -> str:
        """Take one run token back: `revoked`, or `gone` when the forge has
        no such token (already revoked), or why not."""
        if not self.on(business) or not _USER_RE.fullmatch(user or "") or not NAME_RE.fullmatch(name or ""):
            return "off"
        status, _ = self._send(business, "DELETE", f"/users/{user}/tokens/{name}")
        return "revoked" if status == 204 else "gone" if status == 404 else self._why(status)

    def reap(self, business: str, user: str, most_away: int = 1) -> int:
        """Revoke the user's run tokens whose grant has ended. Never a token
        not named like a run's. Returns how many went. `most_away`: so many
        without an answer end it (a mint waits for this one, a sweep doesn't)."""
        found: list = []
        for page in range(1, MAX_TOKEN_PAGES + 1):
            status, raw = self._send(business, "GET", f"/users/{user}/tokens?limit={MAX_LISTED}" + (f"&page={page}" if page > 1 else ""))
            try:
                listed = json.loads(raw) if status == 200 else None
            except ValueError:
                listed = None
            if not isinstance(listed, list):
                break
            found += listed
            if len(listed) < MAX_LISTED:
                break
        now, gone, away = self.clock(), 0, 0
        random.shuffle(found)       # so a few that always hang never keep the same ones behind them
        for item in found:
            name = item.get("name") if isinstance(item, dict) else None
            match = NAME_RE.fullmatch(name) if isinstance(name, str) else None
            if match and int(match.group(1)) <= now:
                why = self.revoke(business, user, name)
                gone += why in ("revoked", "gone")
                away += why == "away"
                if away >= most_away:
                    break           # a forge that hangs keeps this mint's place for one call, never for every name
        return gone

    def _mirrored(self, business: str, target: str) -> bool:
        """A repository of the business's own that lives elsewhere: what the forge has of it is its read-only mirror."""
        owner = target.split("/")[1].lower()
        return self.place(business, "GET", f"/{target}") == "not_at_home" and owner == self.owners.get(business)

    def read(self, business: str, asked: forgereads.Read, http=None, mirror: bool = False) -> tuple:
        """One of the tick's reads (forgereads.py), as the forge's user READER, never as the engine's account
        itself: (the route's answer or None, why). `mirror`: also of the forge's mirror of a repository that lives
        elsewhere, for the MCP kit's publisher alone, which reads its control repository's main (cachepublisher.may_read)."""
        found = forgewake.account(self.forge_dir, business) if business in self.urls else None
        if found is None:
            return None, "no_account" if business in self.urls else "off"
        if not (mirror and self._mirrored(business, asked.target)) and self._held(business, "GET", f"/{asked.target}"):
            return None, "not_at_home"
        auth = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Accept": "application/json", "User-Agent": "agent-broker", "Sudo": forgereads.READER}
        http = http or self.fetch
        try:
            status, total, raw = http(f"{self.urls[business]}/api/v1/{asked.target}", headers)
            # The forge says 404 too when it doesn't know the user it is asked as.
            if status in asked.answers and status != 200:
                if not forgereads.not_there(asked, status, raw):
                    return None, "not_the_forge"
                who, _total, user = http(f"{self.urls[business]}/api/v1/user", headers)
                if not forgereads.is_reader(who, user):
                    return None, "no_reader"
        except OSError:
            return None, "away"
        # A refused account, a redirect, a limit or a failure is trouble, not an answer about the repository.
        if status not in asked.answers:
            return None, self._why(status)
        said = forgereads.answer(asked.kind, status, total, raw)
        return (said, "ok") if said is not None else (None, "forge_answer")

    def checks(self, business: str, repository: str, issue: int, sha: str, again: bool = False) -> tuple:
        """The lab forge's checks on a commit that goes to review: (the
        answer or None, why). The commit is one the run pushed (its handoff
        or WIP branch). The first ask makes the branch `candidate/issue-<N>`
        at it, as the engine's account, which starts them; a later round's
        commit moves it there, which cancels the older one's. No ghost can
        make or move that branch: its token's proxy names its own two alone
        (lab-infra helm/egress-proxy). `again`: the same commit's are started
        once more (cancelled ones). {"candidate": there | started | absent,
        "checks": [{"name", "state", "said"}]}, the latest of each job."""
        if not self.works(business, repository):
            return None, "off"
        repo, branch = f"/repos/{work_repository(repository)}", f"candidate/issue-{int(issue)}"
        where = f"{repo}/branches/{urllib.parse.quote(branch, safe='')}"
        status, raw = self._send(business, "GET", where)
        if status not in (200, 404):
            return None, self._why(status)
        at = ""
        if status == 200:
            try:
                at = str(json.loads(raw)["commit"]["id"])
            except (ValueError, KeyError, TypeError):
                return None, "forge_answer"
        candidate = "there"
        if at != sha or again:
            status, _ = self._send(business, "GET", f"{repo}/git/commits/{sha}?stat=false&files=false&verification=false")
            if status in (404, 422):
                return {"candidate": "absent", "checks": []}, "absent"
            if status != 200:
                return None, self._why(status)
            if at:
                status, _ = self._send(business, "DELETE", where)
                if status not in (204, 404):
                    return None, self._why(status)
            status, _ = self._send(business, "POST", f"{repo}/branches", {"new_branch_name": branch, "old_ref_name": sha})
            if status != 201:
                return None, self._why(status)
            candidate = "started"
        if candidate == "started":
            # Just pushed: an earlier push of this very commit has runs too, and its words (a cancellation) are not this
            # push's. Nothing is told until the next ask, by when the forge has made this push's runs, the newest.
            return {"candidate": candidate, "checks": []}, candidate
        found, why = self._run_checks(business, repo, sha, branch)
        if found is None:
            return None, why
        return {"candidate": candidate, "checks": found}, candidate

    def _actions(self, business: str, repo: str, path: str, pages: int, enough=lambda seen: False) -> tuple:
        """(the newest entries of one of the forge's Actions lists, whole or `enough`, '') or (None, why)."""
        out = []
        for page in range(1, pages + 1):
            status, raw = self._send(business, "GET", f"{repo}/actions/{path}{'&' if '?' in path else '?'}limit={MAX_LISTED}&page={page}")
            if status != 200:
                return None, False, self._why(status)
            try:
                answer = json.loads(raw)
            except ValueError:
                return None, False, "forge_answer"
            got, total = (answer.get("workflow_runs"), answer.get("total_count")) if isinstance(answer, dict) else (None, None)
            if got is None and total == 0:
                got = []
            if not isinstance(got, list) or not isinstance(total, int) or not all(isinstance(x, dict) for x in got):
                return None, False, "forge_answer"
            out += got
            if len(out) >= total or enough(out):
                return out, True, ""
            if not got:
                return out, False, ""                   # a page that says more and gives none: never read as whole
        return out, False, ""

    def _run_checks(self, business: str, repo: str, sha: str, branch: str) -> tuple:
        """([{"name", "state", "said"}] for the lab checks' jobs on `sha`, '') or (None, why): read from the runs the
        push of `branch` started and their jobs, never from the commit's statuses. On Forgejo 15.0.13 any job of a
        repository can write a status of any name on any commit with its own token; a run it cannot (agents
        mergequeue/forge_main.py `checks`, the same rule). Only the newest run of the lab checks' workflow that this
        very push started counts, and a job is green only if every job of its name there is; a list not read to its
        end leaves the rest waiting. The words are those labchecks.judge reads: "Successful in ...", "Failing after
        ...", "Has started running", "Waiting to run", "Has been cancelled", "Has been skipped"."""
        runs, runs_whole, why = self._actions(business, repo, f"runs?head_sha={sha}&event=push", MAX_PULL_PAGES)
        if runs is None:
            return None, why
        newest = {}
        for r in runs:
            if (r.get("commit_sha") == sha and r.get("event") == "push" and r.get("workflow_id") in LAB_CHECKS_FILES
                    and _pushed_ref(r) == f"refs/heads/{branch}" and isinstance(r.get("id"), int) and isinstance(r.get("index_in_repo"), int)
                    and (r["workflow_id"] not in newest or r["id"] > newest[r["workflow_id"]]["id"])):
                newest[r["workflow_id"]] = r
        if not newest:
            return [], ""                             # nothing yet: the waiting job's word is "waiting", never green
        numbers = {r["index_in_repo"]: r["workflow_id"] for r in newest.values()}
        borns = [_moment(r.get("created")) for r in newest.values()]
        born = min(borns) if borns and None not in borns else None    # a run with no readable time: the list is read to its end
        # A job is never older than its run: the list (newest first) is read until a job from before the oldest run, and a
        # job with no time never ends it.
        def before_born(seen) -> bool:
            at = _moment(seen[-1].get("created_at"))
            return born is not None and at is not None and at < born
        tasks, whole, why = self._actions(business, repo, "tasks", MAX_PULL_PAGES, before_born)
        if tasks is None:
            return None, why
        whole = whole and runs_whole                  # a run not read could hold a failed twin of a green name
        words = {}
        for task in tasks:
            if (task.get("head_sha") == sha and task.get("event") == "push" and task.get("run_number") in numbers
                    and task.get("workflow_id") in (None, numbers[task["run_number"]]) and isinstance(task.get("name"), str)
                    and 0 < len(task["name"]) <= 80):            # a longer name is no check's: never cut to one
                name, word = task["name"], str(task.get("status") or "")
                if name not in words and len(words) >= MAX_CHECKS:
                    continue
                # Worst first: a failure over everything, then cancelled, then whatever is not done, then success.
                rank = {"failure": 4, "cancelled": 3, "success": 0}
                if name not in words or rank.get(word, 1) > rank.get(words[name], 1):
                    words[name] = word
        said = {"success": ("success", "Successful in the lab"), "failure": ("failure", "Failing after a run in the lab"),
                "cancelled": ("failure", "Has been cancelled"), "skipped": ("success", "Has been skipped"),
                "running": ("pending", "Has started running")}
        out = [{"name": name, "state": said.get(word, ("pending", "Waiting to run"))[0], "said": said.get(word, ("pending", "Waiting to run"))[1]}
               for name, word in sorted(words.items())]
        if not whole:
            # The rest of the list may hold more of these jobs: whatever said success could still have a failed twin.
            out = [dict(entry, state="pending", said="Waiting to run") if entry["state"] == "success" else entry for entry in out]
        return out, ""

    def _read(self, business: str, path: str, absent: tuple = ()) -> tuple:
        """(the answer as JSON, ''), (None, '') for a status in `absent`, or (None, why not)."""
        status, raw = self._send(business, "GET", path, timeout=PULL_TIMEOUT_SECONDS)
        if status in absent:
            return None, ""
        if status != 200:
            return None, self._why(status)
        try:
            return json.loads(raw), ""
        except ValueError:
            return None, "forge_answer"

    def propose(self, business: str, repository: str, issue: int, head: str, title: str, text: str, review: str,
                approve: bool = True, labels: tuple = ()) -> tuple:
        """`_propose`, one at a time with PR_ROUTE's writes."""
        with self._writing:
            return self._propose(business, repository, issue, head, title, text, review, approve, labels)

    def _propose(self, business: str, repository: str, issue: int, head: str, title: str, text: str, review: str,
                 approve: bool = True, labels: tuple = ()) -> tuple:
        """An approved change's lab pull request: (the answer or None, why).
        Opened as the writer's ghost from `agent/issue-<N>`, onto the working
        copy's default branch, and approved as the reviewer's at exactly
        `head`, the commit the engine's review approved. The lab merge queue's
        lane lands it and can do neither of these (lab-infra docs/forgejo.md,
        "The lane's door"). What is there already is left as it is, so an ask
        may be repeated. {"number", "state": opened | approved | there | absent
        (the forge does not hold the commit) | moved (the branch left it
        meanwhile) | not_ours (someone else's pull request holds the branch)
        | over (its pull request was closed or landed at this very commit)}."""
        if not self.works(business, repository):
            return None, "off"
        moved, why = self._home(business, repository)
        if why and why != "not_home":
            return None, why
        if moved is not None:
            repository = str(moved["full_name"])       # the forge's own name of it, whatever case it was asked in
        repo, branch = f"/repos/{work_repository(repository)}", f"agent/issue-{int(issue)}"
        where, ref = f"{repo}/branches/{urllib.parse.quote(branch, safe='')}", ""
        about, why = self._read(business, repo)
        base = about.get("default_branch") if isinstance(about, dict) else None
        if not isinstance(base, str) or not base:
            return None, why or "forge_answer"
        if moved is not None:
            # Asked again by a step that lost its machine: what a person closed, or the lane landed, meanwhile stays so.
            over, why = self._over_at(business, f"/repos/{repository}", work_repository(repository), branch, head)
            if why:
                return None, why
            if over:
                # An open one goes first: somebody opened it again under another number.
                going, why = self._open_pull(business, f"/repos/{repository}", branch, str(moved.get("default_branch") or ""), work_repository(repository))
                if why:
                    return None, why
                if going is None:
                    return {"number": over, "state": "over"}, "over"
        found, why = self._read(business, where, absent=(404,))
        if why:
            return None, why
        if found is not None:
            ref = str((found.get("commit") or {}).get("id") or "") if isinstance(found, dict) else ""
        if ref != head:
            # An earlier attempt's work holds the branch (the run's own is on its WIP branch): the approved commit replaces it.
            held, why = self._read(business, f"{repo}/git/commits/{head}?stat=false&files=false&verification=false", absent=(404, 422))
            if why:
                return None, why
            if held is None:
                return {"number": 0, "state": "absent"}, "absent"
            if found is not None:
                # Deleting the branch closes the pull requests that come from it; in a moved repository that is its own
                # pull request in home (a fix round's): never done here. Moving the branch needs a push, which this does not do.
                home_now, why = self._home(business, repository)
                if why and why != "not_home":
                    return None, why
                if home_now is not None:
                    repository = str(home_now["full_name"])
                    # Any open pull request from it, onto whichever branch.
                    free, why = self._branch_free(business, repository, branch)
                    if free is None:
                        return None, why
                    if not free:
                        # Its number when it goes onto main, as it should; 0 for one onto another branch.
                        onto_main, _ = self._open_pull(business, f"/repos/{repository}", branch, str(home_now.get("default_branch") or ""), work_repository(repository))
                        return {"number": (onto_main or {}).get("number", 0), "state": "branch_has_pull"}, "branch_has_pull"
                status, _ = self._send(business, "DELETE", where, timeout=PULL_TIMEOUT_SECONDS)
                if status not in (204, 404):
                    return None, self._why(status)
            status, _ = self._send(business, "POST", f"{repo}/branches", {"new_branch_name": branch, "old_ref_name": head}, timeout=PULL_TIMEOUT_SECONDS)
            if status != 201:
                return None, self._why(status)
        # A repository whose main lives on the forge (lab-infra helm/forgejo `homes`): the lab pull request is the home
        # repository's, from the working copy's branch, and the engine's account opens it, so a fork's runs start with
        # no approval to wait for (ghosts have read on home). Its number is the home repository's (100001 on).
        home, why = self._home(business, repository)
        if why and why != "not_home":
            return None, why
        if home is not None:
            repository = str(home["full_name"])        # the forge's own name of it
        opener, into, head_ref = WRITER, repo, branch
        if home is not None:
            opener, into, head_ref, base = "", f"/repos/{repository}", f"{repository.split('/', 1)[0]}{WORK_SUFFIX}:{branch}", str(home.get("default_branch") or "")
            if not base:
                return None, "forge_answer"
        pull, why = self._open_pull(business, into, branch, base, work_repository(repository) if home is not None else "")
        if why:
            return None, why
        state = "there"
        if pull is None:
            status, raw = self._send(business, "POST", f"{into}/pulls", {"head": head_ref, "base": base, "title": title, "body": _no_key_lines(text)}, opener,
                                     PULL_TIMEOUT_SECONDS)
            if status != 201:
                return None, self._why(status)
            try:
                pull = json.loads(raw)
            except ValueError:
                return None, "forge_answer"
            state = "opened"
        number = pull.get("number") if isinstance(pull, dict) else None
        if not isinstance(number, int):
            return None, "forge_answer"
        if (pull.get("user") or {}).get("login") != (self._engine(business) if home is not None else WRITER):
            return {"number": number, "state": "not_ours"}, "not_ours"
        if labels:
            # Before any approval, so the check below (HOLD_LABELS) sees them; as the engine's account.
            status, _ = self._send(business, "POST", f"{into}/issues/{number}/labels", {"labels": list(labels)}, timeout=PULL_TIMEOUT_SECONDS)
            if status != 200:
                return None, self._why(status)
            pull, why = self._read(business, f"{into}/pulls/{number}")
            if why or not isinstance(pull, dict):
                return None, why or "forge_answer"
            if not set(labels) <= {str(l.get("name")) for l in pull.get("labels") or [] if isinstance(l, dict)}:
                return None, "labels_not_set"           # never approve on labels that did not take: the hold check reads them
        if not approve:
            # Published for a person, for its checks, or a fix round: open (or found) at `head`, and nothing approved here.
            now, why = self._read(business, f"{into}/pulls/{number}")
            if why or not isinstance(now, dict):
                return None, why or "forge_answer"
            if (now.get("head") or {}).get("sha") != head:
                return {"number": number, "state": "moved"}, "moved"
            return {"number": number, "state": state}, state
        back, why = self._taken_back(business, into, number, head)
        if back is None:
            return None, why
        if back:
            # Taken back at this very head (by the lane or a person): a repeated ask never approves it again, and an
            # approval that stands beside the take-back is dismissed.
            done, why = self._withdraw(business, into, number, head)
            return ({"number": number, "state": "taken_back"}, "taken_back") if done else (None, why)
        said, why = self._approval(business, into, number, head, official=home is not None)
        if said is None:
            return None, why
        if said == "moved":
            return {"number": number, "state": "moved"}, "moved"
        if said == "no":
            held = sorted({str(l.get("name")) for l in pull.get("labels") or [] if isinstance(l, dict)} & set(HOLD_LABELS))
            if held:
                return {"number": number, "state": "held"}, "held"
            posted, why = self._approve(business, into, number, head, review)
            if posted is None:
                return None, why
            if posted == "taken_back":
                return {"number": number, "state": "taken_back"}, "taken_back"
            state = "opened" if state == "opened" else "approved"
            said, why = self._approval(business, into, number, head, official=home is not None)
            if said is None:
                return None, why
            if said == "moved":
                return {"number": number, "state": "moved"}, "moved"
            if said != "yes":
                return None, "not_official"
        return {"number": number, "state": state}, state

    def _open_pull(self, business: str, repo: str, branch: str, base: str, from_repo: str = "") -> tuple:
        """(the open pull request from `branch` onto `base`, or None; why it could not be read). With `from_repo`, the
        head is that repository's (a home repository's pull request from its working copy); else the same repository's."""
        for page in range(1, MAX_PULL_PAGES + 1):
            listed, why = self._read(business, f"{repo}/pulls?state=open&limit={MAX_LISTED}&page={page}")
            if why or not isinstance(listed, list):
                return None, why or "forge_answer"
            for pull in listed:
                head = (pull.get("head") or {}) if isinstance(pull, dict) else {}
                same = (_same_repo((head.get("repo") or {}).get("full_name"), from_repo) if from_repo
                        else head.get("repo_id") == (pull.get("base") or {}).get("repo_id"))
                if isinstance(pull, dict) and head.get("ref") == branch and (pull.get("base") or {}).get("ref") == base and same:
                    return pull, ""
            if len(listed) < MAX_LISTED:
                return None, ""
        return None, "too_many"

    def _over_at(self, business: str, repo: str, from_repo: str, branch: str, head: str) -> tuple:
        """(the number of the engine's closed or landed pull request from this branch of `from_repo` whose last commit was `head`, or 0; why it could not be read).
        Among the MAX_LISTED that changed last. A listed head is where its branch is now; the pull request's own ref doesn't move.
        `label` is the branch it came from, also once that is deleted; `ref` is then the pull request's own (15.0.13)."""
        listed, why = self._read(business, f"{repo}/pulls?state=closed&sort=recentupdate&limit={MAX_LISTED}")
        if why or not isinstance(listed, list):
            return 0, why or "forge_answer"
        for pull in listed:
            at = (pull.get("head") or {}) if isinstance(pull, dict) else {}
            number = pull.get("number") if isinstance(pull, dict) else None
            if at.get("sha") != head or at.get("label") != branch or not isinstance(number, int) or not _same_repo((at.get("repo") or {}).get("full_name"), from_repo):
                continue
            if (pull.get("user") or {}).get("login") != self._engine(business):
                continue                             # not one this opened: nobody else's ends a ticket's
            kept, why = self._read(business, f"{repo}/git/refs/pull/{number}/head", absent=(404,))
            if why:
                return 0, why
            if any(((one.get("object") or {}).get("sha") == head) for one in (kept if isinstance(kept, list) else [kept]) if isinstance(one, dict)):
                return number, ""
        return 0, ""

    # -- a moved repository's pull requests (PR_ROUTE): the engine's account opens and closes them, and the
    #    reviewer's ghost asks the forge-main lane to land one. Nothing here merges.
    def _home(self, business: str, repository: str) -> tuple:
        """(the home repository's JSON, '') when `repository` (`owner/name`) lives on the forge: there, and no
        mirror any more (the mirrors Job turns one only with its rules, lab-infra helm/forgejo `homes`); else (None, why)."""
        found, why = self._read(business, f"/repos/{repository}", absent=(404,))
        if why:
            return None, why
        # Forgejo names a repository whatever the case it is asked in, so the comparison is too (a differently cased ask is the same home).
        if not isinstance(found, dict) or found.get("mirror") is not False or str(found.get("full_name") or "").lower() != repository.lower():
            return None, "not_home"
        return found, ""

    def pr(self, business: str, repository: str, asked: dict) -> tuple:
        """One ask of PR_ROUTE: (the answer or None, why)."""
        if not self.on(business, repository):
            return None, "off"
        home, why = self._home(business, repository)
        if home is None:
            return None, why
        repository = str(home["full_name"])            # the forge's own name of it, the case every comparison below uses
        with self._writing:
            return {"open": self._pr_open, "close": self._pr_close, "land": self._pr_land, "drop": self._pr_drop,
                    "again": self._pr_again, "draft": self._pr_draft}[asked["action"]](business, repository, home, asked)

    def _pr_again(self, business: str, repository: str, home: dict, asked: dict) -> tuple:
        """Start a pull request's checks again: closed and opened at once, which on Forgejo 15.0.13 starts a new
        `pull_request` run for the same head, the reviews kept (measured by a50f5d71d9c1d95f1). Only the engine's own,
        only at exactly `head`, never merged, a draft, or one already asked of the lane (the reviewer ghost's approval
        stands at that head). The word goes on first, with a hidden line naming the head, so the close reads as what it
        is; a pull request this action closed and could not open is opened by the next ask, and nobody else's close is
        ever undone. {"state": started | closed}."""
        number, head = asked["number"], asked["head"]
        repo, engine = f"/repos/{repository}", self._engine(business)
        pull, why = self._read(business, f"{repo}/pulls/{number}", absent=(404,))
        if why:
            return None, why
        if not isinstance(pull, dict):
            return None, "absent"
        if not engine or (pull.get("user") or {}).get("login") != engine:
            return None, "not_engines"
        if pull.get("merged"):
            return None, "merged"
        if pull.get("draft") or str(pull.get("title") or "").upper().startswith(("WIP:", "[WIP]")):
            return None, "draft"
        if pull.get("state") == "open" and (pull.get("head") or {}).get("sha") != head:
            return {"state": "moved"}, "moved"
        if pull.get("state") == "open":
            # Its timeline must be readable whole before anything is closed: the reopen decides by it.
            seen, why = self._timeline(business, repo, number)
            if seen is None:
                return None, why
            if len(seen) + 8 >= MAX_OPEN_PAGES * MAX_LISTED or 2 * len(json.dumps(seen)) > MAX_ANSWER:
                return None, "timeline_full"           # room for its own word, close and reopen, or nothing is closed
            said, why = self._approval(business, repo, number, head)
            if said is None:
                return None, why
            if said == "moved":
                return {"state": "moved"}, "moved"
            if said == "yes":
                return None, "asked_of_lane"            # the lane may be testing it: a close now would stop that
            status, _ = self._send(business, "POST", f"{repo}/issues/{number}/comments",
                                   {"body": _AGAIN_LINE.format(head) + "\n" + _no_marker_lines(asked["comment"])}, timeout=PULL_TIMEOUT_SECONDS)
            if status != 201:
                return None, self._why(status)
            # Read once more just before the close: a push meanwhile (to be tested anyway) or the lane's ask is never closed.
            said, why = self._approval(business, repo, number, head)
            if said is None:
                return None, why
            if said == "moved":
                return {"state": "moved"}, "moved"
            if said == "yes":
                return None, "asked_of_lane"
            status, _ = self._send(business, "PATCH", f"{repo}/pulls/{number}", {"state": "closed"}, timeout=PULL_TIMEOUT_SECONDS)
            if status not in (200, 201):
                return None, self._why(status)
        for _try in range(2):
            # Each time: still closed by this action at this head, by nobody since (a person's close after ours stands).
            now, why = self._read(business, f"{repo}/pulls/{number}")
            if why or not isinstance(now, dict):
                return None, why or "forge_answer"
            moved = (now.get("head") or {}).get("sha") != head
            if now.get("state") == "open":
                return ({"state": "moved"}, "moved") if moved else ({"state": "started"}, "started")
            ours, why = self._closed_by_again(business, repo, number, engine)
            if ours is None:
                return None, why
            if not ours:
                return None, "closed_by_another"    # closed by a person or another step: never opened again here
            # Our own close is undone even when the branch moved meanwhile (a push starts its own checks): said as moved.
            status, _ = self._send(business, "PATCH", f"{repo}/pulls/{number}", {"state": "open"}, timeout=PULL_TIMEOUT_SECONDS)
            if status in (200, 201):
                return ({"state": "moved"}, "moved") if moved else ({"state": "started"}, "started")
        return {"state": "closed"}, "closed"         # the next ask with this head opens it (`_closed_by_again`)

    def _timeline(self, business: str, repo: str, number: int) -> tuple:
        """(the pull request's whole timeline, '') or (None, why): never a part of it (`_all_at_once`)."""
        timeline, why = self._all_at_once(business, f"{repo}/issues/{number}/timeline")
        if timeline is not None and len(timeline) >= MAX_OPEN_PAGES * MAX_LISTED:
            return None, "too_many"
        return timeline, why

    def _all_at_once(self, business: str, path: str) -> tuple:
        """(a list of one ticket's or pull request's, whole, ''), or (None, why). Asked without a page, Forgejo gives all of it.
        With pages a short one is not the last: what the asker may not see (somebody's pending review, a comment on a line) is
        left out after the page was cut (15.0.13, `ToPullReviewList`, `ListIssueCommentsAndTimeline`). An empty timeline is
        `null` there. One longer than MAX_ANSWER is cut, so it is no JSON: `forge_answer`."""
        listed, why = self._read(business, path)
        if why or not (listed is None or isinstance(listed, list)):
            return None, why or "forge_answer"
        return [entry for entry in listed or [] if isinstance(entry, dict)], ""

    def _closed_by_again(self, business: str, repo: str, number: int, engine: str) -> tuple:
        """(whether this closed pull request was last closed by this action, ''), or (None, why its whole timeline could
        not be read): the newest close is the engine's, and the engine's newest comment is this action's line, for
        whichever head it was then (one pushed since does not strand it). No other caller's words carry that line
        (`_no_marker_lines`)."""
        timeline, why = self._timeline(business, repo, number)
        if timeline is None:
            return None, why
        closes = [e for e in timeline if e.get("type") == "close"]
        if not closes or (closes[-1].get("user") or {}).get("login") != engine:
            return False, ""
        comments = [e for e in timeline if e.get("type") == "comment" and (e.get("user") or {}).get("login") == engine]
        return bool(comments) and str(comments[-1].get("body") or "").startswith("<!-- forge-again head="), ""

    def _branch_free(self, business: str, repository: str, branch: str, at: str = "", besides: int = 0) -> tuple:
        """(whether the working copy's `branch` may go, ''), or (None, why not read): not its default branch; at `at`,
        when given; and no open pull request but `besides` comes from it, in the home repository or the working copy."""
        work = work_repository(repository)
        about, why = self._read(business, f"/repos/{work}")
        if why or not isinstance(about, dict) or not about.get("default_branch"):
            return None, why or "forge_answer"
        if branch == about["default_branch"]:
            return False, ""
        if at:
            found, why = self._read(business, f"/repos/{work}/branches/{urllib.parse.quote(branch, safe='')}", absent=(404,))
            if why:
                return None, why
            if found is not None and str((found.get("commit") or {}).get("id") or "") != at:
                return False, ""
        for where in (repository, work):
            for page in range(1, MAX_OPEN_PAGES + 1):
                listed, why = self._read(business, f"/repos/{where}/pulls?state=open&limit={MAX_LISTED}&page={page}")
                if why or not isinstance(listed, list):
                    return None, why or "forge_answer"
                if any(isinstance(p, dict) and not (where == repository and p.get("number") == besides)
                       and any((p.get(end) or {}).get("ref") == branch and _same_repo(((p.get(end) or {}).get("repo") or {}).get("full_name"), work)
                               for end in ("head", "base")) for p in listed):
                    return False, ""                    # an open pull request comes from it, or goes into it
                if len(listed) < MAX_LISTED:
                    break
            else:
                return None, "too_many"
        return True, ""

    def _pr_drop(self, business: str, repository: str, home: dict, asked: dict) -> tuple:
        """Delete one of the engine's own kinds of branch (`agent/issue-<N>`, a run's `wip/...`) in the working copy, when
        no open pull request comes from it and it is not the default branch: after a landing, or work that never became
        one. {"deleted"}."""
        work, branch = work_repository(repository), asked["branch"]
        free, why = self._branch_free(business, repository, branch)
        if free is None:
            return None, why
        if not free:
            return None, "open_pull"
        status, _ = self._send(business, "DELETE", f"/repos/{work}/branches/{urllib.parse.quote(branch, safe='')}", timeout=PULL_TIMEOUT_SECONDS)
        if status not in (204, 404):
            return None, self._why(status)
        return {"deleted": status == 204}, "dropped"

    def _engine(self, business: str) -> str:
        found = forgewake.account(self.forge_dir, business)
        return found[0] if found else ""

    def _keyed(self, business: str, repository: str, key: str) -> tuple:
        """(the engine's pull request whose text holds exactly this key, or None; why not read). Every open one, then
        the most recently updated closed ones (MAX_PULL_PAGES pages): a key whose pull request closed before those is
        not found, and that is said in docs/security.md."""
        engine = self._engine(business)
        for state, pages in (("open", MAX_OPEN_PAGES), ("closed", MAX_PULL_PAGES)):
            for page in range(1, pages + 1):
                listed, why = self._read(business, f"/repos/{repository}/pulls?state={state}&sort=recentupdate&limit={MAX_LISTED}&page={page}")
                if why or not isinstance(listed, list):
                    return None, why or "forge_answer"
                for pull in listed:
                    keys = _KEY_FIND.findall(str((pull or {}).get("body") or "")) if isinstance(pull, dict) else []
                    if keys == [key] and (pull.get("user") or {}).get("login") == engine:
                        return pull, ""
                if len(listed) < MAX_LISTED:
                    break
            else:
                if state == "open":
                    return None, "too_many"
        return None, ""

    def _pr_open(self, business: str, repository: str, home: dict, asked: dict) -> tuple:
        """A pull request into the home repository from `<owner>-work:<head>`, opened by the engine's account (so a
        fork's runs start with no approval to wait for: ghosts and builders have read on home). One key, one pull
        request: a second ask with the same key answers the first, open or not, even when its branch is gone.
        {"number", "created", "state"}."""
        work, owner = work_repository(repository), repository.split("/", 1)[0]
        if asked["base"] != home.get("default_branch"):
            return None, "not_default_branch"
        pull, why = self._keyed(business, repository, asked["key"])
        if why:
            return None, why
        if pull is not None:
            if not _from_branch(pull, asked["head"]):
                return None, "key_names_another_branch"
            return {"number": pull["number"], "created": False, "state": str(pull.get("state") or "")}, "there"
        found, why = self._read(business, f"/repos/{work}/branches/{urllib.parse.quote(asked['head'], safe='')}", absent=(404,))
        if why:
            return None, why
        if found is None:
            return {"number": 0, "created": False, "state": "absent"}, "absent"
        title = ("WIP: " if asked["draft"] else "") + asked["title"]
        text = _no_key_lines(asked["text"])            # one key line: ours
        body = (text.rstrip() + "\n\n" if text.strip() else "") + _KEY_LINE.format(asked["key"])
        status, raw = self._send(business, "POST", f"/repos/{repository}/pulls", {"head": f"{owner}{WORK_SUFFIX}:{asked['head']}", "base": asked["base"],
                                                                                 "title": title[:MAX_PULL_TITLE], "body": body}, timeout=PULL_TIMEOUT_SECONDS)
        if status != 201:
            return None, self._why(status)
        try:
            number = json.loads(raw).get("number")
        except (ValueError, AttributeError):
            return None, "forge_answer"
        return ({"number": number, "created": True, "state": "open"}, "opened") if isinstance(number, int) else (None, "forge_answer")

    def _pr_draft(self, business: str, repository: str, home: dict, asked: dict) -> tuple:
        """One file of the control repository changed (`text`) or taken away (`text` null), as a pull request of the engine's
        account: a branch of the working copy with one commit on home's newest, then `_pr_open`'s pull request. `was`: the
        file's blob in home the text was made from (null: there was none); another there now refuses (`changed`), so
        nobody's change is written over. One key, one pull request; it says what became of it, and nothing here merges
        or reviews. {"number", "created", "state": open | closed | merged, "head"}."""
        pull, why = self._keyed(business, repository, asked["key"])
        if why:
            return None, why
        if pull is not None:
            head = pull.get("head") or {}
            if not _from_branch(pull, asked["branch"]):
                return None, "key_names_another_branch"
            state = "merged" if pull.get("merged") else str(pull.get("state") or "")
            return {"number": pull["number"], "created": False, "state": state, "head": str(head.get("sha") or "")}, "there"
        work, base, branch = work_repository(repository), str(home.get("default_branch") or ""), asked["branch"]
        blob, why = self._blob(business, repository, asked["path"], base)
        if why:
            return None, why
        if blob != asked["was"]:
            return None, "changed"
        # The working copy follows home by a Job; the branch starts at home's newest whatever that has done.
        tips = []
        for turn in range(2):
            tips = []
            for where in (repository, work):
                found, why = self._read(business, f"/repos/{where}/branches/{urllib.parse.quote(base, safe='')}")
                tip = str(((found or {}).get("commit") or {}).get("id") or "") if isinstance(found, dict) else ""
                if why or not _SHA_RE.fullmatch(tip):
                    return None, why or "forge_answer"
                tips.append(tip)
            if tips[0] == tips[1] or turn:
                break
            status, _ = self._send(business, "POST", f"/repos/{work}/sync_fork", timeout=PULL_TIMEOUT_SECONDS)
            if status not in (200, 204):
                return None, self._why(status)
        if tips[0] != tips[1]:
            return None, "copy_behind"
        there = f"/repos/{work}/branches/{urllib.parse.quote(branch, safe='')}"
        found, why = self._read(business, there, absent=(404,))
        if why:
            return None, why
        if found is not None:
            # Of an ask that ended before its pull request (one key, looked for above). Made anew: what is on it is not known.
            free, why = self._branch_free(business, repository, branch)
            if not free:
                return None, why or "open_pull"
            status, _ = self._send(business, "DELETE", there, timeout=PULL_TIMEOUT_SECONDS)
            if status not in (204, 404):
                return None, self._why(status)
        change = {"operation": "delete" if asked["text"] is None else "update" if asked["was"] else "create", "path": asked["path"],
                  **({"sha": asked["was"]} if asked["was"] else {}), **({} if asked["text"] is None else {"content": base64.b64encode(asked["text"].encode()).decode()})}
        status, _ = self._send(business, "POST", f"/repos/{work}/contents", {"branch": base, "new_branch": branch, "message": asked["title"], "files": [change]},
                               timeout=PULL_TIMEOUT_SECONDS)
        if status != 201:
            return None, self._why(status)
        opened, why = self._pr_open(business, repository, home, {"head": branch, "base": base, "title": asked["title"], "text": asked["body"], "draft": False,
                                                                 "key": asked["key"]})
        if opened is None or not opened["number"]:
            return None, why
        found, _ = self._read(business, there, absent=(404,))
        return {**opened, "head": str(((found or {}).get("commit") or {}).get("id") or "")}, "opened"

    def draft_text(self, business: str, repository: str, path: str, head: str, was: str | None) -> tuple:
        """((the text of a draft's file as its branch has it, the text of the blob `was` in home, None without one), ""), or (None, why).
        Read back, so what is kept is what is there."""
        if not _SHA_RE.fullmatch(head):
            return None, "forge_answer"
        texts = []
        for at in (f"/repos/{work_repository(repository)}/contents/{urllib.parse.quote(path)}?ref={head}", *([f"/repos/{repository}/git/blobs/{was}"] if was else [])):
            found, why = self._read(business, at)
            if why:
                return None, why
            try:
                if found.get("encoding") != "base64" or found.get("type", "file") != "file":
                    return None, "forge_answer"
                texts.append(base64.b64decode(found["content"], validate=True).decode("utf-8"))
            except (AttributeError, KeyError, TypeError, ValueError):
                return None, "forge_answer"
        return (texts[0], texts[1] if was else None), ""

    def _blob(self, business: str, repository: str, path: str, ref: str) -> tuple:
        """(the file's blob there, None without one; why not read)."""
        found, why = self._read(business, f"/repos/{repository}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref, safe='')}", absent=(404,))
        if why or found is None:
            return None, why
        blob = found.get("sha") if isinstance(found, dict) and found.get("type") == "file" else None
        return (blob, "") if isinstance(blob, str) and _SHA_RE.fullmatch(blob) else (None, "forge_answer")

    def _pr_close(self, business: str, repository: str, home: dict, asked: dict) -> tuple:
        """Close a pull request the engine's account opened, saying why, and delete its branch in the working copy
        when asked: never somebody else's pull request, never a branch of home, never a default branch.
        {"closed", "already", "branch_deleted"}."""
        number = asked["number"]
        pull, why = self._read(business, f"/repos/{repository}/pulls/{number}", absent=(404,))
        if why:
            return None, why
        if not isinstance(pull, dict):
            return None, "absent"
        if (pull.get("user") or {}).get("login") != self._engine(business) or not self._engine(business):
            return None, "not_engines"
        already = pull.get("state") != "open"
        if not already:
            status, _ = self._send(business, "POST", f"/repos/{repository}/issues/{number}/comments", {"body": _no_marker_lines(asked["comment"])},
                                   timeout=PULL_TIMEOUT_SECONDS)
            if status != 201:
                return None, self._why(status)
            status, _ = self._send(business, "PATCH", f"/repos/{repository}/pulls/{number}", {"state": "closed"}, timeout=PULL_TIMEOUT_SECONDS)
            if status != 201 and status != 200:
                return None, self._why(status)
        deleted = False
        head = pull.get("head") or {}
        work = work_repository(repository)
        branch = str(head.get("ref") or "")
        if asked["delete_branch"] and _same_repo((head.get("repo") or {}).get("full_name"), work) and _own_branch(branch):
            # Only while the branch is still this pull request's own: at its head, and no other open one comes from it
            # (a branch made again under the same name after an old close is somebody else's work).
            at = str(head.get("sha") or "")
            free, why = self._branch_free(business, repository, branch, at, number) if _SHA_RE.fullmatch(at) else (False, "")
            if free is None:
                return None, why
            if free:
                # Read again just before: what was pushed there meanwhile is not this pull request's (Forgejo's delete takes no
                # expected commit, so a push in the moment between stays a risk; it only ever costs a branch of the engine's own kind).
                tip, why = self._read(business, f"/repos/{work}/branches/{urllib.parse.quote(branch, safe='')}", absent=(404,))
                if why:
                    return None, why
                free = tip is not None and str((tip.get("commit") or {}).get("id") or "") == at
            if free:
                status, _ = self._send(business, "DELETE", f"/repos/{work}/branches/{urllib.parse.quote(branch, safe='')}", timeout=PULL_TIMEOUT_SECONDS)
                if status not in (204, 404):
                    return None, self._why(status)
                deleted = status == 204
        return {"closed": True, "already": already, "branch_deleted": deleted}, "closed"

    def _pr_land(self, business: str, repository: str, home: dict, asked: dict) -> tuple:
        """Ask the forge-main lane to land an approved head: the reviewer ghost's approving review at exactly that
        commit, which is how the lane learns of it (agents mergequeue/forge_main.py). It only starts the lane: the lane
        lands nothing without the store's verdict for this repository, number and head, read again before landing.
        {"state": asked | asked_already | moved | not_open}, or a refusal."""
        number, head = asked["number"], asked["head"]
        pull, why = self._read(business, f"/repos/{repository}/pulls/{number}", absent=(404,))
        if why:
            return None, why
        if not isinstance(pull, dict):
            return None, "absent"
        if pull.get("merged"):
            return {"state": "landed", "commit": str(pull.get("merge_commit_sha") or "")}, "landed"
        if pull.get("state") != "open":
            return {"state": "not_open"}, "not_open"
        if pull.get("draft") or str(pull.get("title") or "").upper().startswith(("WIP:", "[WIP]")):
            return None, "draft"
        if (pull.get("base") or {}).get("ref") != home.get("default_branch") or not _same_repo((pull.get("base") or {}).get("repo", {}).get("full_name"), repository):
            return None, "not_onto_main"
        if not _same_repo(((pull.get("head") or {}).get("repo") or {}).get("full_name"), work_repository(repository)):
            return None, "not_from_working_copy"
        if (pull.get("head") or {}).get("sha") != head:
            return {"state": "moved"}, "moved"
        repo = f"/repos/{repository}"
        # A take-back first, whatever else is there: an approval that stands beside one is dismissed (`_withdraw`).
        back, why = self._taken_back(business, repo, number, head)
        if back is None:
            return None, why
        if back:
            done, why = self._withdraw(business, repo, number, head)
            return ({"state": "taken_back"}, "taken_back") if done else (None, why)
        held = sorted({str(l.get("name")) for l in pull.get("labels") or [] if isinstance(l, dict)} & set(HOLD_LABELS))
        if held:
            return {"state": "held", "reason": held[0]}, "held"
        said, why = self._approval(business, repo, number, head, official=True)
        if said is None:
            return None, why
        if said == "moved":
            return {"state": "moved"}, "moved"
        if said == "yes":
            return {"state": "asked_already"}, "asked_already"
        posted, why = self._approve(business, repo, number, head, asked["approval"])
        if posted is None:
            return None, why
        if posted == "taken_back":
            return {"state": "taken_back"}, "taken_back"
        said, why = self._approval(business, repo, number, head, official=True)
        if said is None:
            return None, why
        if said == "moved":
            return {"state": "moved"}, "moved"
        if said != "yes":
            # Forgejo keeps an approval that does not count `official: false`: the reviewer is not on main's approvers.
            return None, "not_official"
        return {"state": "asked"}, "asked"

    def _reviews(self, business: str, repo: str, number: int) -> tuple:
        """(every review of the pull request, oldest first, ''), or (None, why not read): never a part."""
        return self._all_at_once(business, f"{repo}/pulls/{number}/reviews")

    def _taken_back(self, business: str, repo: str, number: int, head: str, besides=None) -> tuple:
        """(whether this head was ever taken back: a request for changes by the reviewer ghost at it, or an approval of
        it dismissed, but the review `besides`; ''), or (None, why the reviews could not be read): never a guess. Once
        taken back, a head is never approved again here: a new push is a new head."""
        listed, why = self._reviews(business, repo, number)
        if listed is None:
            return None, why
        return any((r.get("user") or {}).get("login") == REVIEWER and r.get("commit_id") == head and (besides is None or r.get("id") != besides)
                   and (r.get("state") == "REQUEST_CHANGES" or (r.get("state") == "APPROVED" and r.get("dismissed"))) for r in listed), ""

    def _approved(self, business: str, repo: str, number: int, head: str, official: bool = False) -> bool:
        """The pull request is at `head` now, and the reviewer ghost's last word there is its approval. False too when
        it could not be read: callers that act on False read again first (`_approval`)."""
        return self._approval(business, repo, number, head, official)[0] == "yes"

    def refused(self, business: str, repository: str, number: int, head: str) -> tuple:
        """A review turned this very commit down: every approval of it by the reviewer ghost still standing is dismissed, whichever run
        asked for it, so the lane never lands it on an older yes (broker.py `verdict_write`). (how many, '') or (None, why): asked again
        then. None where the repository doesn't live on the forge, or the pull request isn't there. A person's Approve is never touched."""
        if not self.on(business, repository):
            return 0, ""
        home, why = self._home(business, repository)
        if home is None:
            return (0, "") if why == "not_home" else (None, why)
        repo = f"/repos/{home['full_name']}"
        with self._writing:
            pull, why = self._read(business, f"{repo}/pulls/{number}", absent=(404,))
            if pull is None:
                return (None, why) if why else (0, "")
            return self._dismiss(business, repo, number, head, "A review of this commit did not approve it.")

    def _withdraw(self, business: str, repo: str, number: int, head: str) -> tuple:
        """Dismiss every approval of the reviewer ghost at `head` still standing: (True, '') or (False, why)."""
        done, why = self._dismiss(business, repo, number, head, "Taken back at this commit: not asked again here.")
        return done is not None, why

    def _dismiss(self, business: str, repo: str, number: int, head: str, message: str) -> tuple:
        """(how many approvals of the reviewer ghost at `head` were dismissed now, '') or (None, why one may still stand)."""
        done = 0
        listed, why = self._reviews(business, repo, number)
        if listed is None:
            return None, why
        for r in listed:
            if ((r.get("user") or {}).get("login") == REVIEWER and r.get("commit_id") == head and r.get("state") == "APPROVED" and not r.get("dismissed")
                    and isinstance(r.get("id"), int)):
                status, _ = self._send(business, "POST", f"{repo}/pulls/{number}/reviews/{r['id']}/dismissals",
                                       {"message": message}, timeout=PULL_TIMEOUT_SECONDS)
                if status != 200:
                    return None, self._why(status)
                done += 1
        return done, ""

    def _approve(self, business: str, repo: str, number: int, head: str, text: str) -> tuple:
        """Post the reviewer ghost's approval at `head`, then look again: a take-back that came while it was posted wins,
        and the approval is dismissed. ("posted" | "taken_back", '') or (None, why)."""
        status, raw = self._send(business, "POST", f"{repo}/pulls/{number}/reviews", {"event": "APPROVED", "body": text, "commit_id": head}, REVIEWER,
                                 PULL_TIMEOUT_SECONDS)
        if status != 200:
            return None, self._why(status)
        try:
            mine = json.loads(raw).get("id")
        except (ValueError, AttributeError):
            mine = None
        if not isinstance(mine, int):
            return None, "forge_answer"
        back, why = self._taken_back(business, repo, number, head, besides=mine)
        if back is None:
            return None, why
        if back:
            done, why = self._withdraw(business, repo, number, head)
            return ("taken_back", "") if done else (None, why)
        return "posted", ""

    def _approval(self, business: str, repo: str, number: int, head: str, official: bool = False) -> tuple:
        """("yes" | "no" | "moved", '') for the reviewer ghost's last word at `head` on the pull request as it is now,
        or (None, why not read)."""
        pull, why = self._read(business, f"{repo}/pulls/{number}")
        if why or not isinstance(pull, dict):
            return None, why or "forge_answer"
        if (pull.get("head") or {}).get("sha") != head:
            return "moved", ""
        listed, why = self._reviews(business, repo, number)
        if listed is None:
            return None, why
        last = None
        for said in listed:
            if (said.get("user") or {}).get("login") == REVIEWER and not said.get("dismissed") and said.get("state") in ("APPROVED", "REQUEST_CHANGES"):
                last = said
        good = (bool(last) and last["state"] == "APPROVED" and last.get("commit_id") == head and not last.get("stale")
                and (not official or last.get("official") is True))
        return ("yes" if good else "no"), ""


def _same_repo(one, other) -> bool:
    """Two names of one repository: Forgejo's names take no case (`Acme/App` is `acme/app`)."""
    return isinstance(one, str) and isinstance(other, str) and bool(one) and one.lower() == other.lower()


def _from_branch(pull: dict, branch: str) -> bool:
    """Is it this branch's? Once the branch is deleted, Forgejo names the pull request's own ref instead (15.0.13), so that is no other branch."""
    return (pull.get("head") or {}).get("ref") in (branch, f"refs/pull/{pull.get('number')}/head")


def _own_branch(branch: str) -> bool:
    """One of the engine's own kinds, which it may delete."""
    return bool(_DROP_RE.fullmatch(branch) or _DRAFT_RE.fullmatch(branch))


def _no_marker_lines(text: str) -> str:
    """A caller's words with no line that could pass for one of the broker's own hidden lines (`forge-again`, `forge-open`)."""
    return "\n".join(line for line in str(text).splitlines() if "forge-again" not in line and "forge-open" not in line)


def _no_key_lines(text: str) -> str:
    """A caller's text with no line that could pass for the engine's own key (`_KEY_LINE`), anywhere in it."""
    return "\n".join(line for line in str(text).splitlines() if "forge-open" not in line)


def _text(value, most: int, needed: bool = False) -> bool:
    return isinstance(value, str) and len(value) <= most and (not needed or bool(value.strip()))


def read_pr(body: bytes) -> dict | None:
    """An ask of the pull-request route, held to its action's shape, or None:
    open {repo, head, base, title, text, draft, key}; close {repo, number, comment, delete_branch};
    land {repo, number, head, approval}; drop {repo, branch}; again {repo, number, head, comment};
    draft {repo, branch, path, text or null, was (a blob) or null, title, body, key}. Every one also {"schema": 1, "action"}."""
    try:
        data = json.loads(body) if len(body) <= MAX_PR_BODY else None
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("action") not in PR_ACTIONS:
        return None
    fields = {"open": {"repo", "head", "base", "title", "text", "draft", "key"}, "close": {"repo", "number", "comment", "delete_branch"},
              "land": {"repo", "number", "head", "approval"}, "drop": {"repo", "branch"}, "again": {"repo", "number", "head", "comment"},
              "draft": {"repo", "branch", "path", "text", "was", "title", "body", "key"}}[data["action"]]
    if set(data) != fields | {"schema", "action"}:
        return None
    if not isinstance(data["repo"], str) or not _REPO_RE.fullmatch(data["repo"]):
        return None
    if "number" in fields and (isinstance(data["number"], bool) or not isinstance(data["number"], int) or not 0 < data["number"] < 10 ** 10):
        return None
    if data["action"] == "open":
        if not all(isinstance(data[k], str) and _BRANCH_RE.fullmatch(data[k]) for k in ("head", "base")) or not isinstance(data["draft"], bool):
            return None
        if not _text(data["title"], MAX_PULL_TITLE, True) or not data["title"].isprintable() or not _text(data["text"], MAX_PR_TEXT):
            return None
        if not isinstance(data["key"], str) or not _KEY_RE.fullmatch(data["key"]):
            return None
    elif data["action"] == "again":
        if not isinstance(data["head"], str) or not _SHA_RE.fullmatch(data["head"]) or not _text(data["comment"], MAX_PR_COMMENT, True):
            return None
    elif data["action"] == "drop":
        if not isinstance(data["branch"], str) or not _own_branch(data["branch"]):
            return None
    elif data["action"] == "draft":
        branch, path, text, was = data["branch"], data["path"], data["text"], data["was"]
        if not isinstance(branch, str) or not _DRAFT_RE.fullmatch(branch) or not isinstance(path, str) or not _DRAFT_PATH_RE.fullmatch(path):
            return None
        if (path == "goals.md") != branch.startswith("goals-draft/") or (was is not None and not (isinstance(was, str) and _SHA_RE.fullmatch(was))):
            return None
        if (text is None and (was is None or path == "goals.md")) or (text is not None and not _text(text, MAX_DRAFT_FILE, True)):
            return None                                    # nothing to take away; and the goals are never taken away
        if not _text(data["title"], MAX_PULL_TITLE, True) or not data["title"].isprintable() or not _text(data["body"], MAX_PR_TEXT):
            return None
        if not isinstance(data["key"], str) or not _KEY_RE.fullmatch(data["key"]):
            return None
    elif data["action"] == "close":
        if not _text(data["comment"], MAX_PR_COMMENT, True) or not isinstance(data["delete_branch"], bool):
            return None
    elif not isinstance(data["head"], str) or not _SHA_RE.fullmatch(data["head"]) or not _text(data["approval"], MAX_PR_NOTE, True):
        return None
    return data


def read_checks(body: bytes) -> dict | None:
    """The ask, held to its shape: {"repo", "issue", "sha", "again"}."""
    try:
        data = json.loads(body) if len(body) <= MAX_CHECKS_BODY else None
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or set(data) != {"repo", "issue", "sha", "again"}:
        return None
    if not isinstance(data["repo"], str) or not _REPO_RE.fullmatch(data["repo"]) or not isinstance(data["sha"], str) or not _SHA_RE.fullmatch(data["sha"]):
        return None
    if isinstance(data["issue"], bool) or not isinstance(data["issue"], int) or not 0 < data["issue"] < 10 ** 9 or not isinstance(data["again"], bool):
        return None
    return data


PULL_LABELS = ("agent", "agent-gated-path", "agent-test-runner")      # the only labels `propose` may put on (controlpaths.GATED_LABEL, RUNNER_LABEL)


def read_pull(body: bytes) -> dict | None:
    """The ask, held to its shape: {"repo", "issue", "head", "title", "text", "review"}, and optionally "approve" (true
    when absent) and "labels" (from PULL_LABELS, each once)."""
    try:
        data = json.loads(body) if len(body) <= MAX_PULL_BODY else None
    except (ValueError, UnicodeDecodeError):
        return None
    base = {"repo", "issue", "head", "title", "text", "review"}
    if not isinstance(data, dict) or not base <= set(data) <= base | {"approve", "labels"}:
        return None
    if not isinstance(data.setdefault("approve", True), bool):
        return None
    labels = data.setdefault("labels", [])
    if not isinstance(labels, list) or len(labels) != len(set(map(str, labels))) or any(label not in PULL_LABELS for label in labels):
        return None
    if not isinstance(data["repo"], str) or not _REPO_RE.fullmatch(data["repo"]) or not isinstance(data["head"], str) or not _SHA_RE.fullmatch(data["head"]):
        return None
    if isinstance(data["issue"], bool) or not isinstance(data["issue"], int) or not 0 < data["issue"] < 10 ** 9:
        return None
    if any(not isinstance(data[name], str) or len(data[name]) > most for name, most in (("title", MAX_PULL_TITLE), ("text", MAX_PULL_TEXT), ("review", MAX_PULL_REVIEW))):
        return None
    if not data["title"].strip() or not data["title"].isprintable() or not data["review"].strip():
        return None
    return data
