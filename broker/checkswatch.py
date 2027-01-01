"""The checks watcher, for the account broker (docs/events.md, "The checks
watcher"; docs/sessions.md, "Live checks").

The screens show the company's GitHub Actions runs while they run: which
pull request or branch, each job and how many of its steps are done. Every
screen reading GitHub itself would spend the shared quota many times over,
so the broker reads it once and sends it to the session store, which serves
it on `GET /v1/checks` and `/v1/svc/checks`.

For each business with an events configuration (on unless the business says
`checks_watch: false`), every PASS_SECONDS:

  1. `GET /v1/checks/wanted` from the store: the open pull requests of the
     company's work (its sessions'), newest first.
  2. With the business's events App (`<events app dir>/<business>/
     github_app_id`, `github_app_private_key`, the files the tick keeper
     reads): its installations (`GET /app/installations`, the App's JWT,
     read again hourly), and for each an installation token with
     `actions: read`, `pull_requests: read` and `metadata: read` and
     nothing else, kept until near its end.
  3. The installation's repositories (`GET /installation/repositories`,
     read again hourly; archived and disabled ones left out), and for each
     its runs in progress and queued (`GET /repos/{repo}/actions/runs?
     status=in_progress`, `?status=queued`).
  4. For each wanted pull request: its head (`GET /repos/{repo}/pulls/{n}`)
     and the runs on it (`?head_sha=`), kept while running and for
     RECENT_SECONDS after they finished, so a screen sees how it ended.
  5. Each kept run's jobs (`GET /repos/{repo}/actions/runs/{id}/jobs`), with
     how many of each job's steps are done.
  6. `POST /v1/checks/live`: the whole set, the runs on pull requests by pull
     request and the rest (a push to the default branch, a schedule, a
     deploy) as `other`.

Every GET sends `If-None-Match` with the ETag of its last answer and reuses
that answer on a 304, which GitHub does not count against the rate limit; the
reads are on the installation's own limit, not a person's or bromigodev's.
A 403 or 429 backs the business off until the reset the answer names. One
log line per change of result word (`event: checks_watch`), never a token, a
key or a JWT.

By a repository's home (homes.py, where projects.yml says each one lives):
a repository on GitHub is read there as above; one whose home is the lab
forge is read from the forge, as its reader account (`forgereads.READER`,
through the engine's account with `Sudo`, as the tick's forge reads are):
its newest workflow runs (`GET /api/v1/repos/{repo}/actions/runs`) and the
newest jobs' tasks (`.../actions/tasks`), in the same shape, so no screen
changes. Forgejo 15 says no steps, so a forge job has 0 of 0. A run's link is
the forge's own web address, which the body names (`forge`). Its working
copy (`<owner>-work/<name>`, forgetokens.work_repository), where a ghost's or a
builder's change is tested before it lands, is read too and shown as the same
repository: a run there belongs to the pull request open in the repository from
its branch when exactly one is, else to none. A working copy that can't be read
is named in `unread` by its own name, beside the repository's runs. A repository
whose home is not known, or whose forge could not be read, is named in the
body's `unread` with why, so a screen can say so instead of showing nothing;
a business whose tick never said where its repositories live has them all on
GitHub, as before.

broker.py starts it. Standard library, and `cryptography` through egress.py
for the App's RS256 signature.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

import forgereads  # beside this file: the forge's reader account and its GET
import forgetokens  # beside this file: a repository's working copy on the forge
import forgewake  # beside this file: the engine's account on the forge
from tickkeeper import Unreachable, _clean, _iso, _parse_time  # beside this file

GITHUB_API = "https://api.github.com"
PASS_SECONDS = 120                 # a business is read at most this often
LOOP_SECONDS = 20
INSTALLATIONS_SECONDS = 60 * 60    # the App's installations and their repositories, read again this often
RECENT_SECONDS = 30 * 60           # a wanted pull request's finished run is kept this long
BACKOFF_SECONDS = 15 * 60
NOT_READY_SECONDS = 60 * 60
MAX_BACKOFF_SECONDS = 2 * 60 * 60
TOKEN_MARGIN = 600
HTTP_SECONDS = 15.0
STORE_SECONDS = 30.0
MAX_ANSWER_BYTES = 4 * 1024 * 1024
MAX_REPOS = 100                    # one page of the installation's repositories
MAX_PRS, MAX_RUNS, MAX_JOBS, MAX_OTHER, MAX_ALL_JOBS = 20, 20, 60, 40, 600   # the store's caps (sessions.py LIVE_MAX_*)
MAX_ETAGS = 2000
PERMISSIONS = {"actions": "read", "pull_requests": "read", "metadata": "read"}
APP_FILES = ("github_app_id", "github_app_private_key")
RUNNING = ("in_progress", "queued", "waiting", "pending", "requested")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_WORD_RE = re.compile(r"[a-z_]{1,40}")
_PATH_RE = re.compile(r"[A-Za-z0-9._/@-]{1,200}")
_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9._~/-]{1,300}")
_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{20,4096}")
GITHUB, FORGE = "github", "forge"
MAX_UNREAD = 500                   # as many as a tick may name (homes.MAX_REPOSITORIES)
FORGE_LIST = 50                    # the newest runs, and the newest jobs' tasks, read a pass from a forge repository
# A forge run's state (Forgejo 15: one word), as GitHub's status and conclusion.
_FORGE_STATE = {"success": ("completed", "success"), "failure": ("completed", "failure"), "cancelled": ("completed", "cancelled"),
                "skipped": ("completed", "skipped"), "running": ("in_progress", None), "waiting": ("queued", None), "blocked": ("queued", None)}
_FORGE_WEB_RE = re.compile(r"(https://[A-Za-z0-9.-]{1,200}(?::[0-9]{1,5})?)/([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100})/actions/runs/([1-9][0-9]{0,17})")
_FORGE_FILE_RE = re.compile(r"[A-Za-z0-9_.-]{1,200}")
_FORGE_HOME_RE = re.compile(r"(https://[A-Za-z0-9.-]{1,200}(?::[0-9]{1,5})?)/([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100})/?")
_PULL_REF_RE = re.compile(r"#([1-9][0-9]{0,9})")
# The forge numbers a moved repository's pull requests from here (scripts/agentlib/pullkeys.py FIRST, lab-infra
# docs/forgejo.md), far above GitHub's: one number never names two pull requests, so the store's (repo, number) is one.
FORGE_FIRST_PULL = 100001
_NOT_REACHED = datetime(1970, 1, 2, tzinfo=timezone.utc)      # Forgejo writes 1970 for a time not reached yet
_FORGE_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?(Z|[+-](0[0-9]|1[0-4]):[0-5][0-9])")
FORGE_PULL_PAGES = 4               # the open pull requests read to name a working copy's branch's change: at most 200
FORGE_STATUS_PAGES = 4             # a commit's statuses read for a run with two tasks of one name: at most 200


def _send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    """(status, headers with lower-case names, body up to MAX_ANSWER_BYTES).
    No proxy, no redirect; a network failure raises Unreachable."""
    from egress import _NoRedirect  # beside this file
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read(MAX_ANSWER_BYTES)
    except urllib.error.HTTPError as error:
        return error.code, {k.lower(): v for k, v in (error.headers or {}).items()}, error.read(MAX_ANSWER_BYTES)
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise Unreachable("github_unreachable") from error


class Refused(Exception):
    """GitHub did not answer a read with what was asked; `word` says how."""

    def __init__(self, word: str):
        super().__init__(word)
        self.word = word


@dataclass
class Keep:
    """What the watcher remembers about one business, in memory only."""
    read_at: float = -1e12
    backoff_until: float = 0.0
    installations: list = field(default_factory=list)
    installations_at: float = -1e12
    tokens: dict = field(default_factory=dict)        # installation -> (token, until)
    repos: dict = field(default_factory=dict)         # installation -> [repo]
    repos_at: dict = field(default_factory=dict)      # installation -> when read
    repos_cut: dict = field(default_factory=dict)     # installation -> the owners a full (maybe cut) page of it named
    etags: dict = field(default_factory=dict)         # url -> (etag, body)
    last: str = ""


class ChecksWatch:
    """One thread for every business whose watcher is on. `relay` is the
    broker's SessionsRelay (the store's writers' port and the relay token)."""

    def __init__(self, businesses, app_dir: str, relay, log, send=_send, clock=time.time, sleep=None, jwt=None, homes=None, forge=None, owners=None):
        self.businesses = sorted(set(businesses))
        self.app_dir, self.relay, self.log, self.send, self.clock = app_dir, relay, log, send, clock
        self._sleep = sleep or (lambda seconds: threading.Event().wait(seconds))
        self._jwt = jwt
        self.keep = {b: Keep() for b in self.businesses}
        # Where each repository lives (homes.py's Homes, broker.homes), or None: all on GitHub, as before.
        self.homes = homes
        # The forge's runs (ForgeRuns), or None: a repository on the forge is unread.
        self.forge = forge
        # {business: its owner on GitHub}: what projects.yml lists, and the forge holds, is the owner's alone.
        self.owners = {b: str(o).lower() for b, o in (owners or {}).items()}
        self._homes_now: dict | None = None   # during a pass: its answers of home()

    def home(self, business: str, repo: str, now: float) -> str | None:
        """"github", "forge", or None: not known. A business whose tick never said has its repositories on GitHub.
        The same answer for a repository all through one pass, whatever the tick says meanwhile."""
        if self._homes_now is None:
            return self._home(business, repo, now)
        key = (business, repo.lower())
        if key not in self._homes_now:
            self._homes_now[key] = self._home(business, repo, now)
        return self._homes_now[key]

    def _home(self, business: str, repo: str, now: float) -> str | None:
        homes = self.homes() if callable(self.homes) else self.homes
        owner = self.owners.get(business)
        if homes is None or not homes.told(business) or (owner and repo.split("/", 1)[0].lower() != owner):
            return GITHUB
        return homes.home_of(business, repo, now)

    # ---- the loop

    def start(self) -> threading.Thread | None:
        if not self.businesses or not getattr(self.relay, "url", ""):
            return None
        thread = threading.Thread(target=self.run, name="checks-watch", daemon=True)
        thread.start()
        self.log(event="checks_watch", result="watching", businesses=self.businesses)
        return thread

    def run(self) -> None:
        while True:
            for business in self.businesses:
                try:
                    self.check(business)
                except Exception as error:  # noqa: BLE001 - one bad pass is a log line; the next tries again
                    self.log(event="checks_watch", result="failed", business=business, reason=type(error).__name__[:40])
            self._sleep(LOOP_SECONDS)

    def check(self, business: str) -> str:
        """One pass for one business: what it found, as one word. Logs each
        result that differs from the last one."""
        keep = self.keep[business]
        now = self.clock()
        if now < keep.backoff_until and not self.told(business):
            return "backing_off"
        if now - keep.read_at < PASS_SECONDS:
            return "not_yet"
        keep.read_at = now
        try:
            word, more = self._pass(business, keep, now)
        except Refused as refused:
            word, more = refused.word, {"until": _iso(keep.backoff_until)} if keep.backoff_until > now else {}
        finally:
            self._homes_now = None
        if word != keep.last:
            self.log(event="checks_watch", result=word, business=business, **more)
        keep.last = word
        return word

    def _pass(self, business: str, keep: Keep, now: float) -> tuple:
        self._homes_now = {}
        status, wanted = self._store("GET", "/v1/checks/wanted", business)
        if status != 200 or not isinstance(wanted, dict):
            return "store_unreachable", {"status": status}
        prs = [p for p in wanted.get("prs") or [] if isinstance(p, dict) and isinstance(p.get("repo"), str) and _REPO_RE.fullmatch(p["repo"])
               and isinstance(p.get("number"), int) and not isinstance(p["number"], bool) and 0 < p["number"] < 10 ** 10][:MAX_PRS]
        on_forge = {repo.lower(): repo for repo in self.forge_repos(business, now)}
        unread: dict = {}         # repo lower -> (repo, why)
        found: dict = {}          # (repo lower, run id) -> (repo, run)
        heads: dict = {}
        tokens: dict = {}         # owner lower -> token
        read: set = set()         # repo lower: GitHub's, read this pass
        try:
            self._github(business, keep, prs, now, found, heads, tokens, on_forge, unread, read)
            # Every repository the tick named: on GitHub and not read there (not in the App's list, or its
            # installation gave no token), or not known: said.
            for repo in self.listed(business, now):
                lower = repo.lower()
                if lower in on_forge or lower in unread or lower in read:
                    continue
                home = self.home(business, repo, now)
                if home == FORGE:
                    on_forge[lower] = repo
                elif home != GITHUB:
                    unread[lower] = (repo, "home_unknown")
                else:
                    # Not in the App's lists: not installed, or past a list GitHub cut at MAX_REPOS.
                    owner = repo.split("/", 1)[0].lower()
                    full = any(owner in keep.repos_cut.get(number, set()) for number in keep.installations)
                    unread[lower] = (repo, "not_listed" if full else "not_installed")
        except Refused as refused:
            if not on_forge and not self.told(business):
                raise
            self._github_unread(business, keep, prs, now, refused.word, found, heads, tokens, on_forge, unread)
        forged, web = [], ""
        if self.forge is not None:
            self.forge.away, self.forge.calls = False, 0
        for repo in sorted(on_forge.values()):
            runs, why, also = self.forge.runs(business, repo, prs, now) if self.forge is not None else (None, "no_forge", [])
            if self.forge is not None and self.forge.away:
                runs, why, also = None, "forge_away", []      # away midway: nothing half-read of it shown, and every later one not asked
            if why:
                unread.setdefault(repo.lower(), (repo, why))      # not read, or not all of it: said, beside what was
            for work, said in also:
                unread.setdefault(work.lower(), (work, said))     # its working copy, by its own name: the repository's runs still shown
            for record in runs or []:
                if web and record["web"] != web:
                    # One forge a business, one address its links are under: a run linking elsewhere is not shown, and said.
                    unread[repo.lower()] = (repo, "forge_link_elsewhere")      # the first word a repository is said with
                    continue
                web = web or record["web"]
                forged.append(record)
        if not tokens and not on_forge and not unread and not self.told(business):
            return "no_token", {}
        try:
            body, jobs = self._body(keep, tokens, found, heads, prs, now, forged)
        except Refused as refused:             # GitHub refused a run's jobs
            if not on_forge and not self.told(business):
                raise
            self._github_unread(business, keep, prs, now, refused.word, found, heads, tokens, on_forge, unread)
            body, jobs = self._body(keep, tokens, found, heads, prs, now, forged)
        if web:
            body["forge"] = web
        if unread:
            # At most MAX_UNREAD, the tick's own repositories first: those are what it may name.
            current = {repo.lower() for repo in self.listed(business, now, moved=False)}
            named = {repo.lower() for repo in self.listed(business, now)}
            first = sorted(unread.items(), key=lambda item: (item[0] not in current, item[0] not in named, item[0]))[:MAX_UNREAD]
            body["unread"] = [{"repo": repo, "why": why} for repo, why in sorted(value for _lower, value in first)]
        status, answer = self._store("POST", "/v1/checks/live", business, body)
        if status != 200:
            return "store_refused", {"status": status}
        running = sum(1 for _repo, run in found.values() if run.get("status") in RUNNING) + sum(1 for r in forged if r["record"]["status"] in RUNNING)
        return ("watching" if found or forged else "quiet"), {"runs": len(found) + len(forged), "running": running, "jobs": jobs,
                                                              "forge_runs": len(forged), "unread": len(unread),
                                                              **({"forge_calls": self.forge.calls} if self.forge is not None and on_forge else {}),
                                                              "refused": (answer or {}).get("refused") if isinstance(answer, dict) else None}

    def _github_unread(self, business: str, keep: Keep, prs: list, now: float, word: str, found: dict, heads: dict, tokens: dict,
                       on_forge: dict, unread: dict) -> None:
        """GitHub could not be read: nothing of it is sent, the forge's repositories still are, and every
        other repository says why it shows nothing."""
        ours = {repo.lower(): repo for number in keep.installations for repo in keep.repos.get(number, [])}
        ours.update({repo.lower(): repo for repo in self.listed(business, now)})
        ours.update({p["repo"].lower(): p["repo"] for p in prs})
        for lower, repo in sorted(ours.items()):
            if lower in on_forge:
                continue
            home = self.home(business, repo, now)
            if home == FORGE:
                on_forge[lower] = repo
            else:
                unread.setdefault(lower, (repo, word if home == GITHUB else "home_unknown"))
        found.clear()
        heads.clear()
        tokens.clear()

    def told(self, business: str) -> bool:
        """Whether the business's tick has said where its repositories live: then every pass sends its set,
        and what could not be read is named in it."""
        homes = self.homes() if callable(self.homes) else self.homes
        return homes is not None and homes.told(business)

    def listed(self, business: str, now: float, moved: bool = True) -> list:
        """Every repository the tick named, wherever it lives (homes.py); `moved`: those it last said moved
        to the forge and has not said are back, too."""
        homes = self.homes() if callable(self.homes) else self.homes
        if homes is None or not homes.told(business):
            return []
        said = homes.snapshot(now).get(business) or {}
        owner = said.get("owner")
        # Those it lists, and those it last said moved to the forge and has not said are back (not known now).
        names = {*(said.get("homes") or {}), *((said.get("moved") or ()) if moved else ())}
        return sorted(f"{owner}/{name}" for name in names if owner)

    def forge_repos(self, business: str, now: float) -> list:
        """The business's repositories whose home is the lab forge now, as its tick last said (homes.py)."""
        return [repo for repo in self.listed(business, now) if self.home(business, repo, now) == FORGE]

    def _github(self, business: str, keep: Keep, prs: list, now: float, found: dict, heads: dict, tokens: dict, on_forge: dict, unread: dict,
                read: set) -> None:
        """The runs of the repositories that live on GitHub, read there into `found`, `heads` and `tokens`; a
        repository of the forge into `on_forge`, one whose home is not known into `unread`. Raises Refused."""
        if now < keep.backoff_until:
            raise Refused("backing_off")
        jwt, why = self._app_jwt(business, now)
        if not jwt:
            keep.backoff_until = max(keep.backoff_until, now + NOT_READY_SECONDS)
            raise Refused(why)
        if now - keep.installations_at >= INSTALLATIONS_SECONDS or not keep.installations:
            keep.installations = self._installations(keep, jwt, now)
            keep.installations_at = now
        if not keep.installations:
            keep.backoff_until = max(keep.backoff_until, now + NOT_READY_SECONDS)
            raise Refused("not_installed")
        for number in keep.installations:
            token = self._token(keep, number, jwt, now)
            if not token:
                continue
            if now - keep.repos_at.get(number, -1e12) >= INSTALLATIONS_SECONDS:
                keep.repos[number], keep.repos_cut[number] = self._repositories(keep, token, now)
                keep.repos_at[number] = now
            for repo in keep.repos.get(number, []):
                tokens.setdefault(repo.split("/", 1)[0].lower(), token)
                home = self.home(business, repo, now)
                if home == FORGE:
                    on_forge.setdefault(repo.lower(), repo)    # its GitHub copy's runs are not its own: read where it lives
                    continue
                if home != GITHUB:
                    unread.setdefault(repo.lower(), (repo, "home_unknown"))
                    continue
                listed = [self._runs(keep, token, f"/repos/{repo}/actions/runs?status={state}&per_page={MAX_RUNS}", now)
                          for state in ("in_progress", "queued")]
                for run in (run for runs in listed for run in runs or []):
                    found[(repo.lower(), run["id"])] = (repo, run)
                if any(runs is None for runs in listed):
                    unread.setdefault(repo.lower(), (repo, "github_missing"))     # it had no list of its runs: not "none running"
                else:
                    read.add(repo.lower())
        for pr in prs:
            home = self.home(business, pr["repo"], now)
            if home == FORGE:
                on_forge.setdefault(pr["repo"].lower(), pr["repo"])   # a pull request of a repository on the forge is the forge's, its number too
                continue
            if home != GITHUB:
                unread.setdefault(pr["repo"].lower(), (pr["repo"], "home_unknown"))
                continue
            # Its own owner's installation's token: another's can't read it (an installation token reads its own repositories alone).
            token = tokens.get(pr["repo"].split("/", 1)[0].lower())
            if token is None:
                unread.setdefault(pr["repo"].lower(), (pr["repo"], "no_token"))       # no installation gave a token to read it with
                continue
            head = self._get(keep, token, f"/repos/{pr['repo']}/pulls/{pr['number']}", now, missing_ok=True)
            sha = head["head"].get("sha") if isinstance(head, dict) and isinstance(head.get("head"), dict) else None
            if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
                unread.setdefault(pr["repo"].lower(), (pr["repo"], "github_missing"))   # a wanted pull request GitHub didn't give
                continue
            heads[(pr["repo"].lower(), pr["number"])] = (pr["repo"], sha)
            listed = self._runs(keep, token, f"/repos/{pr['repo']}/actions/runs?head_sha={sha}&per_page={MAX_RUNS}", now)
            if listed is None:
                unread.setdefault(pr["repo"].lower(), (pr["repo"], "github_missing"))
            for run in listed or []:
                ended = _parse_time(run.get("updated_at"))
                if run.get("status") in RUNNING or (ended is not None and now - ended <= RECENT_SECONDS):
                    found[(pr["repo"].lower(), run["id"])] = (pr["repo"], run)

    def _body(self, keep: Keep, tokens: dict, found: dict, heads: dict, prs: list, now: float, forged: list = ()) -> tuple:
        """The POST body: runs by pull request (wanted ones first), the rest
        as `other`, each kept run with its jobs, within the store's caps.
        `forged`: the runs read from the forge, already with their jobs."""
        order = sorted(found.values(), key=lambda item: (item[1].get("status") not in RUNNING, -(_parse_time(item[1].get("updated_at")) or 0)))
        wanted_order = {(p["repo"].lower(), p["number"]): n for n, p in enumerate(prs)}
        # A wanted pull request's runs by its head, for a run GitHub names no pull request on (a fork's).
        by_head = {(repo.lower(), sha): number for (_repo, number), (repo, sha) in heads.items()}
        by_pr: dict = {}
        other, jobs_left = [], MAX_ALL_JOBS
        # The forge's runs of wanted pull requests take their jobs first: they are read already, and GitHub's
        # are read below as the budget lasts.
        newest = lambda r: (r["record"]["status"] not in RUNNING, -(_parse_time(r["record"]["updated_at"]) or 0))  # noqa: E731 - running first
        first = sorted((f for f in forged if f["number"] is not None and (f["repo"].lower(), f["number"]) in wanted_order), key=newest)
        forged = first + [f for f in forged if f not in first]
        for forge_run in first:
            jobs_left = self._forge_into(forge_run, by_pr, other, jobs_left)
        for repo, run in order:
            number = _pr_number(run, repo) or by_head.get((repo.lower(), _head(run)))
            key = (repo.lower(), number)
            if number is not None and key in wanted_order and (key not in heads or heads[key][1] != _head(run)):
                continue                   # a wanted pull request's run on another commit than its head, or a head not read: not its checks
            record = _record(run)
            if record is None:
                continue
            if number is not None:
                entry = by_pr.setdefault((repo.lower(), number), {"repo": repo, "number": number, "head_sha": _head(run) or "", "runs": []})
                if len(entry["runs"]) >= MAX_RUNS:
                    continue
                target = entry["runs"]
            else:
                if len(other) >= MAX_OTHER or record["branch"] is None or not _SHA_RE.fullmatch(_head(run) or ""):
                    continue
                record = {**record, "repo": repo, "head_sha": _head(run)}
                target = other
            if jobs_left > 0:
                token = tokens.get(repo.split("/", 1)[0].lower())
                listed = self._jobs(keep, token, repo, run["id"], now) if token else []
                record["jobs"] = listed[:min(MAX_JOBS, jobs_left)]
                jobs_left -= len(record["jobs"])
            target.append(record)
        for forge_run in sorted(forged[len(first):], key=newest):
            jobs_left = self._forge_into(forge_run, by_pr, other, jobs_left)
        pulls = sorted((p for p in by_pr.values() if _SHA_RE.fullmatch(p["head_sha"])),
                       key=lambda p: (wanted_order.get((p["repo"].lower(), p["number"]), len(wanted_order)), p["repo"], p["number"]))[:MAX_PRS]
        return {"schema": 1, "read_at": _iso(now), "prs": pulls, "other": other}, MAX_ALL_JOBS - jobs_left

    @staticmethod
    def _forge_into(forge_run: dict, by_pr: dict, other: list, jobs_left: int) -> int:
        """One run read from the forge into the body, its jobs within what is left of the budget; what is left after."""
        record, repo, number, sha = dict(forge_run["record"]), forge_run["repo"], forge_run["number"], forge_run["sha"]
        record["jobs"] = record["jobs"][:max(0, min(MAX_JOBS, jobs_left))]
        if number is not None:
            entry = by_pr.setdefault((repo.lower(), number), {"repo": repo, "number": number, "head_sha": sha, "runs": []})
            if len(entry["runs"]) >= MAX_RUNS:
                return jobs_left
            entry["runs"].append(record)
        else:
            if len(other) >= MAX_OTHER or record["branch"] is None:
                return jobs_left
            other.append({**record, "repo": repo, "head_sha": sha})
        return jobs_left - len(record["jobs"])

    # ---- GitHub

    def _call(self, method: str, path: str, token: str, body: bytes | None = None, etag: str = "") -> tuple:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "agent-broker"}
        if etag:
            headers["If-None-Match"] = etag
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            return self.send(method, GITHUB_API + path, headers, body, HTTP_SECONDS)
        except Unreachable:
            return 0, {}, b""

    def _get(self, keep: Keep, token: str, path: str, now: float, missing_ok: bool = False):
        """A read with its ETag: the answer, the cached one on a 304, None
        when GitHub had none (404, 422) and `missing_ok`. Raises Refused."""
        cached = keep.etags.get(path)
        status, headers, raw = self._call("GET", path, token, etag=cached[0] if cached else "")
        if status == 304 and cached:
            raw = cached[1]
        elif status == 200:
            etag = headers.get("etag", "")
            if etag and len(etag) <= 200:
                if len(keep.etags) >= MAX_ETAGS and path not in keep.etags:
                    keep.etags.pop(next(iter(keep.etags)))
                keep.etags[path] = (etag, raw)
        elif status in (404, 410, 422) and missing_ok:
            return None
        else:
            raise Refused(self._refused(keep, status, headers, now))
        try:
            return json.loads(raw)
        except ValueError:
            raise Refused("github_answer") from None

    def _refused(self, keep: Keep, status: int, headers: dict, now: float) -> str:
        if status in (403, 429):
            keep.backoff_until = max(keep.backoff_until, _reset(headers, now))
            limited = status == 429 or headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
            if not limited:
                keep.tokens.clear()
            return "rate_limited" if limited else "forbidden"
        if status == 401:
            keep.tokens.clear()
        return "github_unreachable" if status == 0 else "github_failed"

    def _runs(self, keep: Keep, token: str, path: str, now: float) -> list | None:
        """The runs GitHub listed, or None when it had no list there (404, 410, 422, or an answer of another shape)."""
        answer = self._get(keep, token, path, now, missing_ok=True)
        runs = answer.get("workflow_runs") if isinstance(answer, dict) else None
        return [r for r in runs if isinstance(r, dict) and isinstance(r.get("id"), int) and not isinstance(r["id"], bool) and 0 < r["id"] < 2 ** 62] \
            if isinstance(runs, list) else None

    def _jobs(self, keep: Keep, token: str, repo: str, run_id: int, now: float) -> list:
        answer = self._get(keep, token, f"/repos/{repo}/actions/runs/{int(run_id)}/jobs?per_page={MAX_JOBS}", now, missing_ok=True)
        jobs = answer.get("jobs") if isinstance(answer, dict) else None
        return [j for j in (_job(job) for job in jobs or [] if isinstance(job, dict)) if j is not None] if isinstance(jobs, list) else []

    def _repositories(self, keep: Keep, token: str, now: float) -> list:
        answer = self._get(keep, token, f"/installation/repositories?per_page={MAX_REPOS}", now, missing_ok=True)
        repos = answer.get("repositories") if isinstance(answer, dict) else None
        listed = sorted(r["full_name"] for r in repos or [] if isinstance(r, dict) and isinstance(r.get("full_name"), str)
                        and _REPO_RE.fullmatch(r["full_name"]) and not r.get("archived") and not r.get("disabled"))[:MAX_REPOS]
        # A full page may be cut: the owners it names, archived ones too, may have more repositories past it.
        full = isinstance(repos, list) and len(repos) >= MAX_REPOS
        return listed, {r["full_name"].split("/", 1)[0].lower() for r in repos if isinstance(r, dict) and isinstance(r.get("full_name"), str)} if full else set()

    def _installations(self, keep: Keep, jwt: str, now: float) -> list:
        status, headers, raw = self._call("GET", "/app/installations?per_page=20", jwt)
        if status != 200:
            raise Refused(self._refused(keep, status, headers, now))
        try:
            found = json.loads(raw)
        except ValueError:
            raise Refused("github_answer") from None
        return sorted(i["id"] for i in found if isinstance(i, dict) and isinstance(i.get("id"), int) and not isinstance(i["id"], bool)
                      and 0 < i["id"] < 10 ** 15 and not i.get("suspended_at")) if isinstance(found, list) else []

    def _token(self, keep: Keep, installation: int, jwt: str, now: float) -> str:
        held = keep.tokens.get(installation)
        if held and held[1] - now > TOKEN_MARGIN:
            return held[0]
        body = json.dumps({"permissions": PERMISSIONS}, separators=(",", ":")).encode()
        status, headers, raw = self._call("POST", f"/app/installations/{installation}/access_tokens", jwt, body)
        if status in (404, 422):
            return ""          # gone, or it has not granted Actions read: the other installations still count
        if status != 201:
            raise Refused(self._refused(keep, status, headers, now))
        try:
            answer = json.loads(raw)
            token, expires = answer["token"], _parse_time(answer["expires_at"])
        except (ValueError, KeyError, TypeError):
            raise Refused("github_answer") from None
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token) or expires is None:
            raise Refused("github_answer")
        keep.tokens[installation] = (token, expires)
        return token

    def _read(self, business: str, name: str, limit: int) -> bytes | None:
        try:
            with open(os.path.join(self.app_dir, business, name), "rb") as handle:
                raw = handle.read(limit + 1)
        except OSError:
            return None
        return raw.strip() if 0 < len(raw) <= limit else None

    def _app_jwt(self, business: str, now: float) -> tuple:
        app_id, key = self._read(business, APP_FILES[0], 64), self._read(business, APP_FILES[1], 16384)
        if app_id is None or key is None:
            return "", "no_app"
        if not re.fullmatch(rb"[1-9][0-9]{0,15}", app_id):
            return "", "app_files"
        try:
            if self._jwt is not None:
                return self._jwt(app_id.decode(), key, now), "made"
            from egress import MintError, app_jwt  # beside this file; needs `cryptography`
            try:
                return app_jwt(app_id.decode(), key, now), "made"
            except MintError as error:
                return "", error.reason
        except (ValueError, TypeError):
            return "", "app_key"

    # ---- the store

    def _store(self, method: str, path: str, business: str, body: dict | None = None) -> tuple:
        token = self.relay.token() if self.relay is not None else None
        if not getattr(self.relay, "url", "") or token is None:
            return 0, None
        base = self.relay.url.rsplit("/v1/", 1)[0]
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Accept": "application/json", "User-Agent": "agent-broker"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        try:
            status, raw = self.relay.send(base + path, headers, data, STORE_SECONDS, method=method)
        except Exception:  # noqa: BLE001 - a store that is away is a pass to try again
            return 0, None
        try:
            return status, json.loads(raw)
        except (ValueError, TypeError):
            return status, None


def _reset(headers: dict, now: float) -> float:
    after = headers.get("retry-after", "")
    if re.fullmatch(r"[0-9]{1,6}", str(after)):
        return now + min(int(after), MAX_BACKOFF_SECONDS)
    reset = headers.get("x-ratelimit-reset", "")
    if re.fullmatch(r"[0-9]{9,11}", str(reset)) and int(reset) > now:
        return min(float(reset), now + MAX_BACKOFF_SECONDS)
    return now + BACKOFF_SECONDS


def _head(run: dict) -> str | None:
    sha = run.get("head_sha")
    return sha if isinstance(sha, str) and _SHA_RE.fullmatch(sha) else None


def _pr_number(run: dict, repo: str) -> int | None:
    """The pull request a run is for, when GitHub names one of the same repository."""
    for pull in run.get("pull_requests") or []:
        if not isinstance(pull, dict):
            continue
        base = ((pull.get("base") or {}).get("repo") or {}).get("name")
        number = pull.get("number")
        if isinstance(number, int) and not isinstance(number, bool) and 0 < number < 10 ** 10 and (base is None or base == repo.split("/", 1)[1]):
            return number
    return None


def _time(value) -> str | None:
    return value if isinstance(value, str) and _TIME_RE.fullmatch(value) else None


def _word(value) -> str | None:
    return value if isinstance(value, str) and _WORD_RE.fullmatch(value) else None


def _record(run: dict) -> dict | None:
    """A run as the store takes it (sessions.py check_live_run), or None."""
    url, workflow, status, event = run.get("html_url"), run.get("path"), _word(run.get("status")), _word(run.get("event"))
    attempt = run.get("run_attempt") if isinstance(run.get("run_attempt"), int) and not isinstance(run.get("run_attempt"), bool) else 1
    if not isinstance(url, str) or not _URL_RE.fullmatch(url) or ".." in url or status is None or event is None:
        return None
    if not isinstance(workflow, str) or not _PATH_RE.fullmatch(workflow):
        workflow = "unknown"
    created, updated = _time(run.get("created_at")), _time(run.get("updated_at"))
    if created is None or updated is None or not 1 <= attempt < 2 ** 31:
        return None
    branch = run.get("head_branch")
    title = _clean(run.get("display_title"), 300) or None
    return {"id": run["id"], "name": _clean(run.get("name"), 120) or "Run", "display_title": title, "workflow": workflow, "status": status,
            "conclusion": _word(run.get("conclusion")), "attempt": attempt, "event": event, "created_at": created,
            "started_at": _time(run.get("run_started_at")), "updated_at": updated, "url": url,
            "branch": branch if isinstance(branch, str) and _PATH_RE.fullmatch(branch) else None, "jobs": []}


def _job(job: dict) -> dict | None:
    status = _word(job.get("status"))
    if status is None:
        return None
    steps = [s for s in job.get("steps") or [] if isinstance(s, dict)][:500]
    runner = _clean(job.get("runner_name"), 100) or None
    return {"name": _clean(job.get("name"), 200) or "Job", "status": status, "conclusion": _word(job.get("conclusion")),
            "started_at": _time(job.get("started_at")), "completed_at": _time(job.get("completed_at")),
            "steps_done": sum(1 for s in steps if s.get("status") == "completed"), "steps_total": len(steps), "runner": runner}


class ForgeRuns:
    """A business's runs on its lab forge (Forgejo 15), as the store takes
    GitHub's. `urls`: {business: the forge's API, events config `forge`};
    `forge_dir`: where the engine's account is (forgewake.account). Every
    read is a GET as the forge's reader (forgereads.READER, `Sudo`), which
    sees the ghosts' team's repositories and writes nothing."""

    def __init__(self, urls: dict, forge_dir: str, http=forgereads.fetch):
        self.urls, self.forge_dir, self.http = dict(urls), forge_dir, http
        # Set when the forge did not answer: no more is asked of it until the next pass (ChecksWatch clears it),
        # so one pass waits on one timeout at most.
        self.away = False
        # GETs asked of the forge this pass (ChecksWatch clears it with `away`): said in the pass's log line.
        self.calls = 0

    def _get(self, business: str, path: str, listed: bool = False, whole: bool = False):
        """(the answer's rows, '') or (None, why). `listed`: the answer is a list itself (statuses), not
        `workflow_runs`; `whole`: the answer as it is, an object (a pull request)."""
        found = forgewake.account(self.forge_dir, business) if business in self.urls else None
        if found is None:
            return None, "no_account" if business in self.urls else "no_forge"
        if self.away:
            return None, "forge_away"
        self.calls += 1
        auth = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Accept": "application/json", "User-Agent": "agent-broker", "Sudo": forgereads.READER}
        try:
            status, _total, raw = self.http(f"{self.urls[business]}/api/v1/{path}", headers, HTTP_SECONDS)
        except OSError:
            self.away = True
            return None, "forge_away"
        if status != 200:
            return None, "forge_refused" if status in (401, 403) else "forge_missing" if status == 404 else "forge_failed"
        try:
            answer = json.loads(raw)
        except (ValueError, RecursionError):
            return None, "forge_answer"
        if whole:
            return (answer, "") if isinstance(answer, dict) else (None, "forge_answer")
        rows = answer if listed else answer.get("workflow_runs") if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            return None, "forge_answer"
        return rows, ""             # a row that is not an object is one that can't be read, alone

    def runs(self, business: str, repo: str, prs: list, now: float) -> tuple:
        """([{record, repo, number, sha, web}], '', []) of the runs to show: every
        one running or waiting, and those of a wanted pull request's head for
        RECENT_SECONDS after they ended, its working copy's included (`_work_runs`);
        or (None, why, []) when it could not be read; or (runs, why, also) when some
        of what the forge sent could not be. `also`: [(its working copy, why)] when
        that could not be read, or not all of it."""
        if not _REPO_RE.fullmatch(repo):
            return None, "forge_answer", []
        quoted = "/".join(urllib.parse.quote(part, safe="") for part in repo.split("/"))
        # The forge's own address, as it names the repository itself: a run linking anywhere else is not its own.
        found, why = self._get(business, f"repos/{quoted}", whole=True)
        if found is None:
            return None, why, []
        home = _FORGE_HOME_RE.fullmatch(found.get("html_url") or "") if isinstance(found.get("html_url"), str) else None
        if home is None or home.group(2).lower() != repo.lower():
            return None, "forge_answer", []
        runs, why = self._get(business, f"repos/{quoted}/actions/runs?limit={FORGE_LIST}&page=1")
        if runs is None:
            return None, why, []
        elsewhere = False
        # A pull request numbered below the forge's first is GitHub's, from before the repository moved: not the forge's to give.
        wanted = {p["number"] for p in prs if p["repo"].lower() == repo.lower() and p["number"] >= FORGE_FIRST_PULL}
        made_all = [_forge_run(run, repo) for run in runs]
        for n, made in enumerate(made_all):
            if made is not None and made["web"] != home.group(1):
                made_all[n], elsewhere = None, True
        # A pull request's head: the commit of its newest run, read from the rows as sent, so an unreadable
        # newest run hides the pull request's older ones rather than showing them as its head's.
        heads: dict = {}
        for made in sorted((m for m in made_all if m and m["number"] is not None), key=lambda m: m["record"]["id"]):
            heads[made["number"]] = made["sha"]           # the forge numbers its runs in order: the highest is the newest
        for row, made in zip(runs, made_all):
            ref = row.get("prettyref") if isinstance(row, dict) else None
            said = [e for e in ((row.get("trigger_event"), row.get("event")) if isinstance(row, dict) else ()) if isinstance(e, str) and e]
            maybe_pull = not said or said[0].startswith("pull_request")
            if made is None and isinstance(ref, str) and _PULL_REF_RE.fullmatch(ref) and maybe_pull:
                heads[int(ref[1:])] = None                # it may be the newest push: none of the older ones is shown as the head's
        # A wanted pull request's head as the forge says it: a push that started no workflow leaves its
        # older runs on another commit, not the head's.
        unclear = ""
        for number in sorted(wanted):
            pull, why = self._get(business, f"repos/{quoted}/pulls/{number}", whole=True)
            sha = (pull.get("head") or {}).get("sha") if isinstance(pull, dict) and isinstance(pull.get("head"), dict) else None
            if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
                heads[number], unclear = None, unclear or why or "forge_answer"    # that one's runs alone not shown, and said
                continue
            heads[number] = sha
        kept = []
        for made in made_all:
            if made is None or (made["number"] is not None and made["sha"] != heads.get(made["number"])):
                continue
            ended = _parse_time(made["record"]["updated_at"])
            if made["record"]["status"] in RUNNING or (made["number"] in wanted and ended is not None and now - ended <= RECENT_SECONDS):
                kept.append(made)
        # A run the forge sent that can't be read: the rest are shown, and the repository says not all of it was.
        # One word a repository: a link elsewhere first, then a pull request not given, then what could not be read.
        partial = ("forge_link_elsewhere" if elsewhere else "") or unclear or ("forge_run_unreadable" if any(made is None for made in made_all) else "")
        if kept:
            fill, why = self._jobs_of(business, repo, kept)
            if fill is None:
                return None, "forge_link_elsewhere" if elsewhere else why, []
            partial = partial or fill
        # Its working copy (`<owner>-work/<name>`), where a ghost's or a builder's change is tested before it lands: its
        # runs shown as the repository's own, each with the pull request its branch is open as, or none.
        more, also = self._work_runs(business, repo, home.group(1), wanted, now)
        if self.away:
            return None, "forge_away", []
        return kept + more, partial, also

    def _jobs_of(self, business: str, repo: str, kept: list):
        """Each kept run's jobs, from `repo`'s tasks (and a commit's statuses for two tasks of one name): ('' or why
        not all of them could be read, ''), or (None, why) when the tasks could not be read at all."""
        quoted = "/".join(urllib.parse.quote(part, safe="") for part in repo.split("/"))
        tasks, why = self._get(business, f"repos/{quoted}/actions/tasks?limit={FORGE_LIST}&page=1")
        if tasks is None:
            return None, why
        by_run, bad = _forge_tasks(tasks)
        places_of: dict = {}           # a commit: its statuses' jobs, {(run number, job name): places}, or None
        for made in kept:
            named = by_run.get(made["run_number"], {})
            places = {}
            if any(len(rows) > 1 for rows in named.values()):
                # Two tasks of one name: a job run again, or two jobs of one name. The commit's statuses say
                # each job's place in the run; without them none is folded into another.
                if made["sha"] not in places_of:
                    places_of[made["sha"]] = self._places(business, quoted, repo, made["sha"])
                places = _places_by_name(places_of[made["sha"]], made["run_number"], named)
            jobs, attempt = _forge_jobs(made["run_number"], named, places)
            made["record"]["jobs"], made["record"]["attempt"] = jobs[:MAX_JOBS], attempt
        return ("forge_run_unreadable" if bad else ""), ""      # a task it can't read may be a job's newest time: said

    def _work_runs(self, business: str, repo: str, web: str, wanted: set, now: float) -> tuple:
        """([runs], [(the working copy, why)]): the working copy's runs to show, as the repository's own (`repo`), each
        running or waiting, or of a wanted pull request's head for RECENT_SECONDS after it ended. A run's pull request
        is the one open in the repository from the working copy's branch the run is on, when exactly one is; else none,
        never a guess. A working copy the forge doesn't show, or one that answers out of shape, is named with why; the
        repository's own runs are shown all the same."""
        work = forgetokens.work_repository(repo)
        quoted = "/".join(urllib.parse.quote(part, safe="") for part in work.split("/"))
        runs, why = self._get(business, f"repos/{quoted}/actions/runs?limit={FORGE_LIST}&page=1")
        if runs is None:
            return [], [] if self.away else [(work, why)]
        made_all = [_forge_run(run, work) for run in runs]
        odd = any(made is None or made["web"] != web for made in made_all)     # unreadable, or linking to another forge
        # A push to one of its branches (a pull request is opened in the repository, never in its working copy),
        # running, or ended lately enough to be a wanted pull request's newest.
        candidates = [m for m in made_all if m is not None and m["web"] == web and m["number"] is None and m["record"]["branch"]
                      and (m["record"]["status"] in RUNNING or now - (_parse_time(m["record"]["updated_at"]) or 0) <= RECENT_SECONDS)]
        if not candidates:
            return [], [(work, "forge_run_unreadable")] if odd else []
        opened, why = self._opened(business, repo, work)
        if opened is None:
            return [], [] if self.away else [(work, why)]
        kept = []
        for made in candidates:
            branch = made["record"]["branch"]
            number, head = opened.get(branch, (None, None))
            record = made["record"]
            if number is not None:
                if made["sha"] != head:
                    continue                        # an older push of the change: not its head's
                ended = _parse_time(record["updated_at"])
                if not (record["status"] in RUNNING or (number in wanted and ended is not None and now - ended <= RECENT_SECONDS)):
                    continue
            elif record["status"] not in RUNNING:
                continue
            kept.append(dict(made, repo=repo, number=number))
        fill, why = self._jobs_of(business, work, kept) if kept else ("", "")
        if fill is None:
            return [], [] if self.away else [(work, why)]
        return kept, [(work, "forge_run_unreadable")] if odd or fill else []

    def _opened(self, business: str, repo: str, work: str) -> tuple:
        """({branch of the working copy: (number, head commit)} of the pull requests open in `repo` from `work`, a branch
        only when exactly one is open from it; ''), or (None, why)."""
        quoted = "/".join(urllib.parse.quote(part, safe="") for part in repo.split("/"))
        seen: dict = {}
        for page in range(1, FORGE_PULL_PAGES + 1):
            rows, why = self._get(business, f"repos/{quoted}/pulls?state=open&limit={FORGE_LIST}&page={page}", listed=True)
            if rows is None:
                return None, why
            for row in rows:
                head = row.get("head") if isinstance(row, dict) else None
                origin = (head or {}).get("repo") if isinstance(head, dict) else None
                number, ref, sha = row.get("number") if isinstance(row, dict) else None, (head or {}).get("ref"), (head or {}).get("sha")
                if (isinstance(origin, dict) and str(origin.get("full_name") or "").lower() == work.lower() and isinstance(ref, str)
                        and isinstance(number, int) and not isinstance(number, bool) and number >= FORGE_FIRST_PULL
                        and isinstance(sha, str) and _SHA_RE.fullmatch(sha)):
                    seen.setdefault(ref, []).append((number, sha))
            if len(rows) < FORGE_LIST:
                break
        return {ref: found[0] for ref, found in seen.items() if len(found) == 1}, ""

    def _places(self, business: str, quoted: str, repo: str, sha: str) -> dict | None:
        """{(run number, the status's words before its event): the job places it names}, from the commit's
        statuses: Forgejo 15 writes one for each job, `<workflow> / <job> (<event>)` at `.../runs/<n>/jobs/<i>`,
        with no creator. A status a person or a token wrote names its creator and is not read. None when
        they could not all be read."""
        rows: list = []
        for page in range(1, FORGE_STATUS_PAGES + 1):
            found, _why = self._get(business, f"repos/{quoted}/commits/{sha}/statuses?limit={FORGE_LIST}&page={page}&sort=oldest", listed=True)
            if found is None:
                return None
            rows += found
            if len(found) < FORGE_LIST:
                break
        else:
            return None
        at = re.compile(rf"/{re.escape(repo)}/actions/runs/([1-9][0-9]{{0,17}})/jobs/([0-9]{{1,5}})", re.IGNORECASE)
        jobs: dict = {}
        for row in rows:
            if not isinstance(row, dict) or "creator" not in row or row["creator"] is not None or not isinstance(row.get("target_url"), str):
                continue                   # the forge's own job statuses alone
            where, context = at.fullmatch(row["target_url"]), row.get("context")
            if where is None or not isinstance(context, str) or "/ " not in context:
                continue
            jobs.setdefault((int(where.group(1)), context.rsplit(" (", 1)[0]), set()).add(int(where.group(2)))
        return jobs


def _forge_time(value) -> str | None:
    """A forge time as the store takes it, in UTC whatever offset the forge wrote it with; None for one not
    reached (Forgejo writes 1970) or not a time with its zone."""
    if not isinstance(value, str) or not _FORGE_TIME_RE.fullmatch(value):
        return None
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    # Written from the time itself, to the second: no rounding can carry it into another day or year.
    return at.strftime("%Y-%m-%dT%H:%M:%SZ") if at > _NOT_REACHED else None


def _forge_run(run: dict, repo: str) -> dict | None:
    """One forge run (Forgejo 15 `actions/runs`) as a store record, with its
    repository, pull request number, commit, web address and number in the
    repository; None when anything is off."""
    if not isinstance(run, dict):
        return None
    state = _FORGE_STATE.get(run["status"]) if isinstance(run.get("status"), str) else None
    sha, file, ref, link = run.get("commit_sha"), run.get("workflow_id"), run.get("prettyref"), run.get("html_url")
    number_in_repo = run.get("index_in_repo")
    web = _FORGE_WEB_RE.fullmatch(link) if isinstance(link, str) else None
    if (state is None or not isinstance(run.get("id"), int) or isinstance(run["id"], bool) or not 0 < run["id"] < 2 ** 62
            or not isinstance(number_in_repo, int) or isinstance(number_in_repo, bool) or not isinstance(sha, str) or not _SHA_RE.fullmatch(sha)
            or not isinstance(file, str) or not _FORGE_FILE_RE.fullmatch(file) or not isinstance(ref, str) or web is None
            or web.group(2).lower() != repo.lower() or web.group(3) != str(number_in_repo) or ".." in link):
        return None
    if run.get("need_approval") is True and state[0] != "completed":
        state = ("waiting", None)
    created, updated = _forge_time(run.get("created")), _forge_time(run.get("updated"))
    event = _word(run.get("trigger_event")) or _word(run.get("event"))
    if created is None or updated is None or event is None:
        return None
    # A pull request's run: the forge names it `#<n>`; a branch of that name is no pull request.
    pull = _PULL_REF_RE.fullmatch(ref) if event.startswith("pull_request") else None
    if not pull and not _PATH_RE.fullmatch(ref):
        return None                   # a branch the store can't name (`#1`, a space): a run that can't be read, said so
    branch = None if pull else ref
    record = {"id": run["id"], "name": file[:120], "display_title": _clean(run.get("title"), 300) or None, "workflow": file, "status": state[0],
              "conclusion": state[1], "attempt": 1, "event": event, "created_at": created, "started_at": _forge_time(run.get("started")),
              "updated_at": updated, "url": link, "branch": branch, "jobs": []}
    return {"record": record, "repo": repo, "number": int(pull.group(1)) if pull else None, "sha": sha, "web": web.group(1),
            "run_number": number_in_repo}


def _forge_tasks(tasks: list) -> tuple:
    """({a run's number in its repository: {job name: [its tasks, oldest first]}}, how many could not be
    read) of the forge's tasks (one each time a job ran)."""
    out: dict = {}
    bad = 0
    for task in tasks:
        if not isinstance(task, dict):
            bad += 1
            continue
        number, name, task_id = task.get("run_number"), task.get("name"), task.get("id")
        state = _FORGE_STATE.get(task["status"]) if isinstance(task.get("status"), str) else None
        if (not isinstance(number, int) or isinstance(number, bool) or not isinstance(task_id, int) or isinstance(task_id, bool)
                or not isinstance(name, str) or not _clean(name, 200) or state is None):
            bad += 1
            continue
        # By the job's name as the forge spells it: what is cleaned for a screen is no job's identity.
        out.setdefault(number, {}).setdefault(name, []).append((task_id, state, task))
    for named in out.values():
        for rows in named.values():
            rows.sort(key=lambda row: row[0])
    return out, bad


def _places_by_name(found: dict | None, number: int, named: dict) -> dict | None:
    """{(run number, job name): how many jobs of that name the run has} of `_places`' statuses: a status
    is a job's whose name its words end with (`CI / build`, `/ build` for a workflow with no name), the
    longest such name. None when the statuses could not be read."""
    if found is None:
        return None
    out: dict = {}
    for (run, words), places in found.items():
        if run != number:
            continue
        name = max((n for n in named if words.endswith(f"/ {n}")), key=len, default=None)
        if name is not None:
            out.setdefault((number, name), set()).update(places)
    return {key: len(places) for key, places in out.items()}


def _forge_jobs(number: int, named: dict, places: dict | None) -> tuple:
    """([jobs], attempt) of one run: each job as it last ran, and the most
    times one of them ran. `places`: how many jobs of each name the run has
    (_places). Only a name of one job is folded to its newest task; a name
    of two jobs, or one not known, keeps every task, so no job is hidden
    behind another, and counts toward the attempt as tasks over places (at
    least that many times) when its places are known. Forgejo 15 tells no
    steps."""
    out, attempt = [], 1
    for name, rows in named.items():
        known = (places or {}).get((number, name)) if places is not None else None
        if len(rows) == 1 or known == 1:
            current = rows[-1:]                         # one job of the name: its newest task is how it last ran
            attempt = max(attempt, len(rows))
        else:
            # Two jobs of one name, or not known: the tasks don't say which job each is, so which ran again
            # can't be told. Every task is shown, none folded into another and hidden; with the places
            # known, one of them ran at least tasks/places times.
            current = rows
            if known:
                attempt = max(attempt, -(-len(rows) // known))
        for task_id, state, task in current:
            out.append((task_id, {"name": _clean(name, 200), "status": state[0], "conclusion": state[1], "started_at": _forge_time(task.get("run_started_at")),
                                  "completed_at": _forge_time(task.get("updated_at")) if state[0] == "completed" else None,
                                  "steps_done": 0, "steps_total": 0, "runner": None}))
    return [job for _id, job in sorted(out, key=lambda item: item[0])], min(attempt, 2 ** 31 - 1)


def businesses_of(settings, config) -> list:
    """The businesses whose watcher is on: every business with an events
    configuration, unless it says `checks_watch: false`."""
    names = {b.name for b in settings.businesses}
    return sorted(b for b in getattr(config, "businesses", {}) if b in names and b not in set(getattr(config, "unwatched", ())))


__all__ = ["ChecksWatch", "ForgeRuns", "Keep", "businesses_of", "PASS_SECONDS", "PERMISSIONS"]
