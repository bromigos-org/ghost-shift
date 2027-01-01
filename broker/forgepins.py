"""The lab's pins once their repository lives on the lab forge (docs/lab-pins.md, "At the forge").

The round (the infrastructure repository's scripts/pins/follow.py) works out
which image moves. It runs in the lab as a pod of its own and holds no login:
it reads through this broker and hands it the finished change, and this broker
checks it, pushes it and opens it as the forge account `user`. Two pods ask,
each proven by its projected ServiceAccount token (queuepod.py):

    the round's pod
      POST /v1/lab-pins/read  {"schema": 1, "from": "github" | "forge", "path", "params"?}
        a GET from READS, of the repositories in `reads` alone
        {"schema": 1, "from": "store", "path", "accept"?}: the lab's registry, STORE alone
        {"schema": 1, "from": "history", "path": "<commit>"} -> a git bundle of
        the infrastructure repository up to that commit (its checkout: the
        round has no login to clone with)
      POST /v1/lab-pins/act   {"schema": 1, "act": "look"}
        {"act": "propose", "base", "title", "body", "files": {path: text}}
        {"act": "close", "number", "comment"}
        {"act": "ticket", "title", "body"}   {"act": "ticket_done", "number", "comment"}
        {"act": "says", "commit", "rows": [{"context", "state", "said"}], "comment"}
    the merge queue's pod
      POST /v1/forge/pins-may-land   what mergequeue/forge_pins.py leaves to ask
        -> 200 {"schema": 1, "repo", "sha", "why"}   "" when they may land now

What this broker does with the account (the forge's admin login acts as it,
Forgejo's `Sudo`; it has no key of its own to keep):

  * writes to one branch, BRANCH, of the infrastructure repository's working
    copy, made anew from main's tip for each change; never to main, a tag or
    another branch;
  * opens and closes pull requests from that branch, and touches none that the
    account did not open;
  * files and closes its own tickets;
  * says on a commit of main what the lab made of it (`says`): the statuses SAID
    alone, written by the engine's own account. The engine takes them for the
    lab's word because no job, ghost or person signs in as that account
    (agentlib/shipping.py `lab_wrote`), so nothing else here may write a status.

A change is taken only onto main as it is now, and only of files that main's
own pins/sources.yaml and pins/after.yaml name (NEVER is not among them,
whatever they say). It lands by the merge queue's lane, which works the whole
change out again (mergequeue/forge_pins.py) and asks here about what only the
lab knows, for that moment: is each image where its pin says, is each waiting
setting due, is no call on and no dump running. Anything unread is a no.

Never a token or a file's text in the log. Standard library only.
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

import egress
import forgereads
import forgewake
import labpins
import queuepod

__all__ = ["READ_ROUTE", "ACT_ROUTE", "LAND_ROUTE", "ROUTES", "MAX_BODY", "PinsConfig", "PinsConfigError", "PinsDesk", "parse_config"]

READ_ROUTE, ACT_ROUTE, LAND_ROUTE = "/v1/lab-pins/read", "/v1/lab-pins/act", "/v1/forge/pins-may-land"
ROUTES = (READ_ROUTE, ACT_ROUTE, LAND_ROUTE)
MAX_BODY = {READ_ROUTE: 8 * 1024, ACT_ROUTE: 8 * 1024 * 1024, LAND_ROUTE: 256 * 1024}
BRANCH, TITLE, SOURCES, AFTER = labpins.PIN_BRANCH, labpins.PIN_TITLE, *labpins.PIN_FILES
NEVER = (SOURCES, "scripts/pins/", ".github/", ".forgejo/", ".gitea/")
TICKET_LABELS = ("bug", "agent-ready")
AUTHOR = {"name": "Lab follows main", "email": "lab-follows-main@users.noreply.github.com"}
MAX_FILES, MAX_TEXT = 60, 512 * 1024
CLOSED_LOOK = 30                  # the account's newest closed pull requests a round is told of
MAX_LOG = 16 * 1024 * 1024
MAX_BUNDLE = 96 * 1024 * 1024        # 13 MB on 2026-12-22
SECONDS = 20
_SHA_RE, _DIGEST_RE = re.compile(r"[0-9a-f]{40}"), re.compile(r"sha256:[0-9a-f]{64}")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
_IMAGE_RE = re.compile(r"[a-z0-9][a-z0-9.:-]{0,120}(?:/[a-z0-9][a-z0-9._-]{0,120}){1,6}")
_FILE_RE = re.compile(r"(?!.*(?:^|/)\.{1,2}(?:/|$))[A-Za-z0-9._][A-Za-z0-9._/-]{0,250}")
_WORKFLOW_RE = re.compile(r"[A-Za-z0-9._-]{1,100}\.ya?ml")
_LANE_RE = re.compile(r"<!-- forge-main (\{.*\}) -->")
_COUNT, _WORD = re.compile(r"[1-9][0-9]{0,3}"), re.compile(r"[A-Za-z0-9._/-]{1,100}")
# What starts a build whose image is pinned: a push, or main's own workflow started again (the runners' images, weekly).
BUILT_ON = ("push", "schedule", "workflow_run", "workflow_dispatch")
# What a round reads of the forge, of all that forgereads.py can: where commits stand, never a file or a pull request.
FORGE_KINDS = ("branch", "commit", "commits", "compare", "statuses")
# What the lab says of a commit of main: does it run what that commit pins (per image, and all of it), and did the change do there what it said.
SAID, SAID_STATES = re.compile(r"lab/running(?:/[a-z0-9][a-z0-9-]{0,62})?|lab/verify"), ("pending", "success", "failure", "error")
MAX_SAID = 100
# GitHub's answers that never change: two commits compared, and what a finished run's jobs were and said (the round asks
# only about runs that succeeded). The round's pod keeps nothing from one round to the next, so they are kept here.
_FOR_GOOD = re.compile(r"/repos/[^/]+/[^/]+/(?:compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}|actions/runs/[0-9]+/jobs|check-runs/[0-9]+/annotations|actions/jobs/[0-9]+/logs)(?:\?.*)?")
MAX_KEPT = 32 * 1024 * 1024
# And what it asks about a build the forge made (scripts/pins/forge_builds.py): its runs, their jobs, and the workflow that made it.
_PAGE = {"limit": _COUNT, "page": re.compile(r"[1-9][0-9]{0,3}")}
FORGE_BUILDS = (
    (re.compile(r"/actions/runs"), {**_PAGE, "head_sha": _SHA_RE, "event": _WORD}),
    (re.compile(r"/actions/tasks"), _PAGE),
    (re.compile(r"/commits"), {**_PAGE, "sha": _SHA_RE, **dict.fromkeys(("stat", "verification", "files"), re.compile("false"))}),
    (re.compile(r"/raw/\.forgejo/workflows/[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}"), {"ref": _SHA_RE}),
)
# The image itself, in the lab's registry: its tags, a manifest, and its small configuration. Never a layer (MAX_STORE).
STORE = re.compile(r"engine/[a-z0-9][a-z0-9._-]{0,99}/(?:tags/list|manifests/(?:sha-[0-9a-f]{40}|sha256:[0-9a-f]{64})|blobs/sha256:[0-9a-f]{64})")
_ACCEPT = re.compile(r"[A-Za-z0-9.+*/;=, -]{0,600}")
MAX_STORE = 4 * 1024 * 1024
# What a round reads of GitHub: what follows the repository, and its parameters (scripts/pins/lab_pins.py).
READS = (
    (re.compile(r"/actions/workflows/[A-Za-z0-9._-]{1,100}/runs"), {"branch": _WORD, "event": _WORD, "status": _WORD, "per_page": _COUNT, "head_sha": _SHA_RE}),
    (re.compile(r"/actions/runs/[0-9]{1,15}/jobs"), {"per_page": _COUNT}),
    (re.compile(r"/actions/jobs/[0-9]{1,15}/logs"), {}),
    (re.compile(r"/check-runs/[0-9]{1,15}/annotations"), {"per_page": _COUNT}),
    (re.compile(r"/compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}"), {"per_page": _COUNT}),
    (re.compile(r"/commits"), {"sha": _SHA_RE, "path": _FILE_RE, "per_page": _COUNT}),        # a path's last commit, where a comparison's list of files is cut
)


class PinsConfigError(ValueError):
    pass


class Away(Exception):
    """What was asked could not be read or done; the text is for the asker and the log."""


@dataclass(frozen=True)
class PinsConfig:
    business: str
    repository: str
    user: str                # the account on the forge
    store: str               # the lab's registry as the pins name it
    store_url: str           # and where this broker reads it
    running: str             # what the lab runs (the infrastructure repository's helm/lab-pins)
    reads: tuple
    rounds: "queuepod.QueueConfig"


def parse_config(text: str, businesses) -> PinsConfig:
    """{"business", "repository", "user", "store", "store_url", "running", "reads": [...], "round":
    {"namespace", "service_account", "audience"}}. A mistake stops the broker."""
    try:
        data = json.loads(text)
        if not isinstance(data, dict) or set(data) != {"business", "repository", "user", "store", "store_url", "running", "reads", "round"}:
            raise PinsConfigError("business, repository, user, store, store_url, running, reads and round, and nothing else")
        name = data["repository"].split("/", 1)[-1]
        rounds = queuepod.parse_queue_config(json.dumps({"businesses": {data["business"]: {**data["round"], "repositories": [name], "routes": ["pin_round"]}}}), businesses)
    except queuepod.QueueConfigError as error:
        raise PinsConfigError(f"round: {error}") from None
    except (ValueError, TypeError, AttributeError) as error:
        raise error if isinstance(error, PinsConfigError) else PinsConfigError(f"not in shape ({type(error).__name__})") from None
    for part, shape in (("repository", _REPOSITORY_RE), ("user", _NAME_RE), ("store", re.compile(r"[a-z0-9][a-z0-9.-]{0,120}:[0-9]{2,5}")),
                        ("store_url", re.compile(r"http://[a-z0-9.-]{1,200}:[0-9]{2,5}")), ("running", re.compile(r"http://[a-z0-9.-]{1,200}(:[0-9]{2,5})?/v1/running"))):
        if not isinstance(data[part], str) or not shape.fullmatch(data[part]):
            raise PinsConfigError(f"{part}: not in shape")
    if not isinstance(data["reads"], list) or not data["reads"] or not all(isinstance(r, str) and _REPOSITORY_RE.fullmatch(r) for r in data["reads"]):
        raise PinsConfigError("reads: the repositories the images are built from")
    return PinsConfig(data["business"], data["repository"], data["user"], data["store"], data["store_url"], data["running"], tuple(data["reads"]), rounds)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def fetch(url: str, headers: dict, method: str = "GET", limit: int = MAX_LOG, direct: bool = True, body: bytes | None = None) -> tuple:
    """(status, headers, bytes); raises OSError without an answer. No redirect is followed: a log's is, by hand and without the token."""
    opener = urllib.request.build_opener(_NoRedirect, *([urllib.request.ProxyHandler({})] if direct else []))
    try:
        with opener.open(urllib.request.Request(url, data=body, method=method, headers=headers), timeout=SECONDS) as answer:
            raw = answer.read(limit + 1)
            if len(raw) > limit:
                raise OSError("too long")
            return answer.status, answer.headers, raw
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers, b""
    except (urllib.error.URLError, http.client.HTTPException, ValueError) as error:
        raise OSError(type(error).__name__) from None


def _digest_of(ref) -> str:
    return ref.rsplit("@", 1)[1] if isinstance(ref, str) and "@sha256:" in ref else ""


def _pushed(text: str, image: str, commit: str) -> str:
    """The digest a publish job says it pushed for sha-<commit> (the infrastructure repository's lab_pins.py `digest_from`)."""
    named = re.search(re.escape(image) + r":sha-" + commit + r"@(sha256:[0-9a-f]{64})", text)
    if named:
        return named[1]
    found = set(re.findall(r"\bsha-" + commit + r": digest: (sha256:[0-9a-f]{64}) size:", text))
    return found.pop() if len(found) == 1 else ""       # this line names no image: two of them say nothing of ours


@dataclass
class PinsDesk:
    """No configuration: no route."""
    config: PinsConfig | None = None
    url: str = ""                      # the forge's
    forge_dir: str = ""                # and its engine's account (forgewake.py)
    github: object = None              # labpins.LabPinsDesk: its read-only App, as for the round on GitHub
    live: object = None                # deskstarter.DeskStarter.live
    clock: object = time.time
    fetch: object = staticmethod(fetch)
    pause: object = time.sleep
    rounds: "queuepod.QueueDesk" = field(default_factory=lambda: queuepod.QueueDesk())
    _token: tuple = ("", 0.0)
    _acting: threading.Lock = field(default_factory=threading.Lock)
    _keeping: threading.Lock = field(default_factory=threading.Lock)
    _kept: dict = field(default_factory=dict)         # path -> GitHub's answer for good, oldest first

    # ---- reading

    def _send(self, method: str, path: str, data=None, sudo: str = "", limit: int = MAX_LOG) -> tuple:
        """(status, bytes) of the forge as the engine's account, or as `sudo`."""
        found = forgewake.account(self.forge_dir, self.config.business)
        if found is None:
            raise Away("no_account")
        headers = {"Authorization": "Basic " + base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode(), "Accept": "application/json", "User-Agent": "agent-broker",
                   **({"Sudo": sudo} if sudo else {}), **({"Content-Type": "application/json"} if data is not None else {})}
        status, _, raw = self.fetch(f"{self.url}/api/v1{path}", headers, method=method, body=None if data is None else json.dumps(data).encode(), limit=limit)
        return status, raw

    def _forge(self, method: str, path: str, data=None, sudo: str = "", good: tuple = (200,)) -> object:
        """The forge's answer as the engine's account, or as `sudo`. Raises Away for any other status; None for a 404 in `good`."""
        status, raw = self._send(method, path, data, sudo)
        if status not in good:
            raise Away(f"forge_{status}")
        if status == 404 or not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise Away("forge_answer") from None

    def _github_read(self, path: str) -> tuple:
        """(status, bytes) of one GET with the events App's read-only token for `reads`, kept until shortly before it ends."""
        token, until = self._token
        if until <= self.clock():
            token, until = self.github.read_token(self.clock())
            if not token:
                raise Away(until)
            until = self.clock() + 50 * 60
            self._token = (token, until)
        status, headers, raw = self.fetch(egress.GITHUB_API + path, {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                                                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agent-broker"}, direct=False)
        if status in (301, 302, 307) and path.endswith("/logs"):
            place = headers.get("Location") or ""
            if not place.startswith("https://"):
                raise Away("github_redirect")
            status, _, raw = self.fetch(place, {"User-Agent": "agent-broker"}, direct=False)
        if status == 401:
            self._token = ("", 0.0)
        return status, raw

    def _github_kept(self, path: str) -> tuple:
        with self._keeping:
            if path in self._kept:
                return 200, self._kept[path]
        status, raw = self._github_read(path)
        if status == 200 and _FOR_GOOD.fullmatch(path):
            with self._keeping:
                self._kept[path] = raw
                while sum(map(len, self._kept.values())) > MAX_KEPT:
                    del self._kept[next(iter(self._kept))]
        return status, raw

    def _github_json(self, path: str) -> object:
        status, raw = self._github_read(path)
        if status != 200:
            raise Away(f"github_{status}")
        return json.loads(raw)

    def history(self, asked: dict) -> bytes:
        """The repository up to one commit, as the forge bundles it."""
        if set(asked) != {"schema", "from", "path"} or not _SHA_RE.fullmatch(str(asked["path"])):
            raise ValueError
        status, raw = self._send("GET", f"/repos/{self.config.repository}/archive/{asked['path']}.bundle", None, forgereads.READER, MAX_BUNDLE)
        if status != 200 or not raw.startswith(b"# v"):
            raise Away(f"forge_{status}")
        return raw

    def read(self, asked: dict) -> dict:
        """One read for the round. Raises ValueError for one that is not on the list."""
        if asked.get("from") == "store":
            return self._store(asked)
        if set(asked) - {"schema", "from", "path", "params"} or asked.get("from") not in ("github", "forge") or not isinstance(asked.get("path"), str):
            raise ValueError
        params = asked.get("params") or {}
        built = self._build_read(asked["path"], params) if asked["from"] == "forge" else ""
        if built:
            status, raw = self._send("GET", built, None, forgereads.READER)
        elif asked["from"] == "forge":
            found = forgereads.parse({"schema": 1, "path": asked["path"], "params": params}, self.config.repository.split("/", 1)[0])
            if found is None or found.kind not in FORGE_KINDS or not any(found.repo.lower() == r.split("/", 1)[1].lower() for r in (*self.config.reads, self.config.repository)):
                raise ValueError
            status, raw = self._send("GET", "/" + found.target, None, forgereads.READER)
        else:
            repo = next((r for r in self.config.reads if asked["path"].startswith(f"/repos/{r}/")), None)
            rest = asked["path"][len(f"/repos/{repo}"):] if repo else ""
            allowed = next((names for shape, names in READS if repo and shape.fullmatch(rest)), None)
            if allowed is None or not isinstance(params, dict) or not all(n in allowed and isinstance(v, str) and allowed[n].fullmatch(v) for n, v in params.items()):
                raise ValueError
            status, raw = self._github_kept(asked["path"] + ("?" + urllib.parse.urlencode(params) if params else ""))
        return {"schema": 1, "status": status, "text": raw.decode("utf-8", "replace") if status == 200 else ""}

    def _build_read(self, path: str, params) -> str:
        """The forge's address of one read about a build, or '' when it is not one of those."""
        repo = next((r for r in (*self.config.reads, self.config.repository) if path.startswith(f"repos/{r}/")), None)
        rest = path[len(f"repos/{repo}"):] if repo else ""
        allowed = next((names for shape, names in FORGE_BUILDS if repo and shape.fullmatch(rest)), None)
        if allowed is None:
            return ""
        if not isinstance(params, dict) or not all(n in allowed and isinstance(v, str) and allowed[n].fullmatch(v) for n, v in params.items()):
            raise ValueError
        return "/" + path + ("?" + urllib.parse.urlencode(params) if params else "")

    def _store(self, asked: dict) -> dict:
        """One read of the lab's registry, byte for byte: the asker works the digest out from it."""
        path, accept = asked.get("path"), asked.get("accept", "")
        if set(asked) - {"schema", "from", "path", "accept"} or not isinstance(path, str) or not STORE.fullmatch(path) or not isinstance(accept, str) or not _ACCEPT.fullmatch(accept):
            raise ValueError
        status, _, raw = self.fetch(f"{self.config.store_url}/v2/{path}", {"Accept": accept} if accept else {}, limit=MAX_STORE)
        try:
            return {"schema": 1, "status": status, "text": raw.decode("utf-8") if status == 200 else ""}
        except UnicodeDecodeError:
            raise Away("store_not_text") from None

    def _about(self) -> tuple:
        """(main's name, its tip)."""
        home = self._forge("GET", f"/repos/{self.config.repository}")
        if home.get("mirror") or not home.get("default_branch"):
            raise Away("not_home")                     # it lives on GitHub still, or again: nothing is written here
        base = home["default_branch"]
        return base, self._tip(self.config.repository, base)

    def _tip(self, repository: str, branch: str) -> str:
        found = self._forge("GET", f"/repos/{repository}/branches/{urllib.parse.quote(branch, safe='')}", good=(200, 404))
        return str(((found or {}).get("commit") or {}).get("id") or "")

    @property
    def work(self) -> str:
        owner, name = self.config.repository.split("/", 1)
        return f"{owner}-work/{name}"

    def _text(self, path: str, ref: str) -> tuple:
        """(the file's text, its blob's id) on `ref`; ("", "") when it is not there."""
        found = self._forge("GET", f"/repos/{self.config.repository}/contents/{urllib.parse.quote(path)}?ref={ref}", good=(200, 404))
        if not isinstance(found, dict) or found.get("type") != "file":
            return "", ""
        return base64.b64decode(found["content"]).decode("utf-8"), str(found["sha"])

    # ---- the round's change

    def _own(self, pull) -> bool:
        head = (pull or {}).get("head") or {}
        return (isinstance(pull, dict) and (pull.get("user") or {}).get("login") == self.config.user and head.get("ref") == BRANCH
                and str((head.get("repo") or {}).get("full_name") or "").lower() in ("", self.work.lower()))

    def _pulls(self, state: str, pages: int) -> list:
        out = []
        for page in range(1, pages + 1):
            listed = self._forge("GET", f"/repos/{self.config.repository}/pulls?state={state}&sort=recentupdate&limit=50&page={page}")
            out += [p for p in listed if self._own(p)]
            if len(listed) < 50:
                break
        return out

    def _tickets(self) -> list:
        out = []
        for page in range(1, 5):
            listed = self._forge("GET", f"/repos/{self.config.repository}/issues?state=open&type=issues&created_by={self.config.user}&limit=50&page={page}")
            out += [i for i in listed if (i.get("user") or {}).get("login") == self.config.user and not i.get("pull_request")]
            if len(listed) < 50:
                break
        return out

    def look(self) -> dict:
        """What a round needs to know: main's tip, its open pull request, how the newest closed ones ended, its open tickets."""
        base, tip = self._about()
        closed = []
        for pull in self._pulls("closed", 2)[:CLOSED_LOOK]:
            why = ""
            if not pull.get("merged"):
                for word in self._forge("GET", f"/repos/{self.config.repository}/issues/{int(pull['number'])}/comments") or []:
                    said = _LANE_RE.search(str(word.get("body") or ""))
                    if said and (word.get("user") or {}).get("login") != self.config.user:
                        why = str(json.loads(said[1]).get("why") or "")[:300]
            closed.append({**self._pull(pull), "merged": bool(pull.get("merged")), "closed_at": pull.get("closed_at") or "", "why": why})
        return {"base": base, "tip": tip, "open": [self._pull(p) for p in self._pulls("open", 10)], "closed": closed,
                "tickets": [{"number": i["number"], "title": i.get("title") or "", "body": i.get("body") or ""} for i in self._tickets()]}

    @staticmethod
    def _pull(pull: dict) -> dict:
        return {"number": pull["number"], "title": pull.get("title") or "", "body": pull.get("body") or "", "head": (pull.get("head") or {}).get("sha") or "",
                "created_at": pull.get("created_at") or "", "labels": [str(label.get("name")) for label in pull.get("labels") or []]}

    def _close(self, number: int, comment: str):
        self._forge("POST", f"/repos/{self.config.repository}/issues/{number}/comments", {"body": comment[:4000]}, self.config.user, (201,))
        self._forge("PATCH", f"/repos/{self.config.repository}/pulls/{number}", {"state": "closed"}, self.config.user, (200, 201))

    def _no_branch(self) -> None:
        """Its branch is gone. Looked for first: Forgejo answers 500 to the end of one that is not there (15.0.13)."""
        if self._tip(self.work, BRANCH):
            self._forge("DELETE", f"/repos/{self.work}/branches/{BRANCH}", None, self.config.user, (204, 404))

    def propose(self, asked: dict) -> dict:
        """The round's change as one commit on main's tip, on BRANCH, and its pull request. The one before it is
        closed: a branch cannot be moved over the forge's API, and a new number keeps each change's checks its own.
        Raises ValueError for a change that is not the bot's to make."""
        files, base, title, body = (asked[name] for name in ("files", "base", "title", "body"))
        if (not isinstance(files, dict) or not 0 < len(files) <= MAX_FILES or not all(isinstance(p, str) and _FILE_RE.fullmatch(p) and isinstance(t, str) and len(t) <= MAX_TEXT for p, t in files.items())
                or not isinstance(base, str) or not _SHA_RE.fullmatch(base) or not isinstance(title, str) or not title.startswith(TITLE + ":") or len(title) > 250 or "\n" in title
                or not isinstance(body, str) or len(body) > 60000):
            raise ValueError
        name, tip = self._about()
        if tip != base:
            raise Away("main_moved")
        allowed = {AFTER}
        for path in (SOURCES, AFTER):
            lines = self._text(path, tip)[0].split("\n")
            allowed.update(labpins._FILE_LINE_RE.findall("\n".join(line for line in lines if not line.lstrip().startswith("#"))))
        change = []
        for path, text in sorted(files.items()):
            if path not in allowed or any(path == p or (p.endswith("/") and path.startswith(p)) for p in NEVER):
                raise Away(f"not_the_bots_file:{path[:120]}")
            there, blob = self._text(path, tip)
            if not blob:
                raise Away(f"no_such_file:{path[:120]}")
            if there != text:
                change.append({"operation": "update", "path": path, "sha": blob, "content": base64.b64encode(text.encode()).decode()})
        if not change:
            raise Away("nothing_changes")
        work = f"/repos/{self.work}"
        # The working copy's main is moved on to main's by the engine's own account: this one writes no main, not even there.
        # A merge's webhook moves it too (forgewake.py), and the forge says 400 to whoever comes second: where it stands decides.
        for wait in (0, 1, 2, 3):
            self.pause(wait)
            if self._tip(self.work, name) == tip:
                break
            self._send("POST", f"{work}/sync_fork/{urllib.parse.quote(name, safe='')}")
        else:
            if self._tip(self.work, name) != tip:
                raise Away("working_copy_behind")
        for pull in self._pulls("open", 10):
            self._close(int(pull["number"]), f"A newer change takes its place.\n\n<!-- lab-pins {json.dumps({'op': 'replaced'})} -->")
        self._no_branch()
        self._forge("POST", f"{work}/contents", {"branch": name, "new_branch": BRANCH, "message": f"{title}\n\n{body[:2000]}", "files": change, "author": AUTHOR, "committer": AUTHOR},
                    self.config.user, (201,))
        pull = self._forge("POST", f"/repos/{self.config.repository}/pulls", {"head": f"{self.work.split('/', 1)[0]}:{BRANCH}", "base": name, "title": title, "body": body}, self.config.user, (201,))
        # The forge ends every pull request of a deleted branch, and does so later than it answers: this new one too, when it
        # comes after it (seen on 15.0.13, in the same second). One deletion ends it once, so it is opened again.
        for wait in (1, 2, 4):
            self.pause(wait)
            pull = self._forge("GET", f"/repos/{self.config.repository}/pulls/{int(pull['number'])}")
            if pull.get("state") == "closed" and not pull.get("merged"):
                pull = self._forge("PATCH", f"/repos/{self.config.repository}/pulls/{int(pull['number'])}", {"state": "open"}, self.config.user, (200, 201))
                break
        return self._pull(pull)

    def act(self, asked: dict) -> dict:
        act = asked.get("act")
        shape = {"look": set(), "propose": {"base", "title", "body", "files"}, "close": {"number", "comment"}, "ticket": {"title", "body"}, "ticket_done": {"number", "comment"},
                 "says": {"commit", "rows", "comment"}}.get(act)
        if shape is None or set(asked) != {"schema", "act", *shape}:
            raise ValueError
        with self._acting:
            return self._act(act, asked)

    def _act(self, act: str, asked: dict) -> dict:
        if act == "look":
            return self.look()
        if act == "propose":
            return self.propose(asked)
        if act == "says":
            return self.says(asked)
        self._about()
        repo = f"/repos/{self.config.repository}"
        if act == "ticket":
            if not all(isinstance(asked[n], str) and asked[n].strip() for n in ("title", "body")) or len(asked["title"]) > 250 or len(asked["body"]) > 60000:
                raise ValueError
            made = self._forge("POST", f"{repo}/issues", {"title": asked["title"], "body": asked["body"]}, self.config.user, (201,))
            # Its account may not label (it only reads main's repository): these two, on its own ticket, are the engine's to put on.
            self._forge("POST", f"{repo}/issues/{int(made['number'])}/labels", {"labels": list(TICKET_LABELS)})
            return {"number": made["number"]}
        number, comment = asked["number"], asked["comment"]
        if isinstance(number, bool) or not isinstance(number, int) or number < 1 or not isinstance(comment, str) or not comment.strip():
            raise ValueError
        if act == "close":
            if not self._own(self._forge("GET", f"{repo}/pulls/{number}")):
                raise Away("not_its_own")
            self._close(number, comment)
            self._no_branch()
        else:
            issue = self._forge("GET", f"{repo}/issues/{number}")
            if (issue.get("user") or {}).get("login") != self.config.user or issue.get("pull_request"):
                raise Away("not_its_own")
            self._forge("POST", f"{repo}/issues/{number}/comments", {"body": comment[:4000]}, self.config.user, (201,))
            self._forge("PATCH", f"{repo}/issues/{number}", {"state": "closed"}, self.config.user, (200, 201))
        return {"number": number}

    def says(self, asked: dict) -> dict:
        """What the lab made of a commit of main, as commit statuses. One that says the same already is left alone. `comment`: on
        the change that landed as that commit, once, when `lab/verify` gets its last word; "" for none."""
        commit, rows, comment = asked["commit"], asked["rows"], asked["comment"]
        if (not isinstance(commit, str) or not _SHA_RE.fullmatch(commit) or not isinstance(comment, str) or not isinstance(rows, list) or not 0 < len(rows) <= MAX_SAID
                or not all(isinstance(r, dict) and set(r) == {"context", "state", "said"} and all(isinstance(v, str) for v in r.values()) and SAID.fullmatch(r["context"])
                           and r["state"] in SAID_STATES for r in rows) or len({r["context"] for r in rows}) != len(rows)):
            raise ValueError
        _, tip = self._about()
        if not self._contains(self.config.repository, commit, tip):
            raise Away("not_on_main")
        repo, mine, there = f"/repos/{self.config.repository}", forgewake.account(self.forge_dir, self.config.business)[0], {}
        for page in range(1, 41):
            listed = self._forge("GET", f"{repo}/commits/{commit}/statuses?limit=50&page={page}&sort=oldest") or []
            there.update({s.get("context"): (s.get("status"), s.get("description")) for s in listed if (s.get("creator") or {}).get("login") == mine})
            if len(listed) < 50:
                break
        else:
            raise Away("too_many_statuses")            # the newest would not be known
        written = []
        for row in rows:
            said = " ".join(row["said"].split())[:140]
            if there.get(row["context"]) != (row["state"], said):
                self._forge("POST", f"{repo}/statuses/{commit}", {"context": row["context"], "state": row["state"], "description": said}, good=(201,))
                written.append(row)
        if comment.strip() and any(r["context"] == "lab/verify" and r["state"] in ("success", "failure") for r in written):
            for page in range(1, 6):
                listed = self._forge("GET", f"{repo}/pulls?state=closed&sort=recentupdate&limit=50&page={page}") or []
                landed = next((p for p in listed if p.get("merged") and p.get("merge_commit_sha") == commit), None)
                if landed is not None:
                    self._forge("POST", f"{repo}/issues/{int(landed['number'])}/comments", {"body": comment[:4000]}, self.config.user, (201,))
                if landed is not None or len(listed) < 50:
                    break
        return {"written": len(written)}

    # ---- may it land now?

    def why_not(self, asked: dict) -> str:
        """Why these pins may not land at this moment, or ''. Raises Away when that cannot be told."""
        if labpins.quiet(self.clock()):
            return "the store's nightly dumps run (11:25 to 12:05 UTC)"
        live = self.live() if self.live is not None else None
        if live is None:
            raise Away("no_desk_state")
        if live:
            return "a call is on VECTOR's desk, and a pin would roll the lab under it"
        self._about()
        for pin in asked["pins"]:
            why = self._image(pin)
            if why:
                return f"{pin['source']}: {why}"
        snap = None
        for entry in asked["entries"]:
            if not self._contains(entry["repo"], entry["contains"], entry["commit"]):
                return f"{entry['id']}: {entry['source']} at {entry['commit'][:12]} does not contain {entry['contains'][:12]} yet"
            if entry["wait"] == "running":
                if snap is None:
                    status, _, raw = self.fetch(self.config.running, {})
                    if status != 200:
                        raise Away(f"running_{status}")
                    snap = json.loads(raw)
                why = self._runs(entry, snap)
                if why:
                    return f"{entry['id']}: {why}"
        return ""

    def _image(self, pin: dict) -> str:
        """Why the image a pin names is not known to be there, or ''. The lab's registry is asked itself. GitHub's gives
        our private images to no login this broker has: for those the word is the build's own, the successful publish job
        of that very commit on main, which says the digest it pushed."""
        host, _, path = pin["image"].partition("/")
        if host == self.config.store:
            # By the commit's own tag, which is made once and never moved: a digest alone could be any image's there.
            status, headers, _ = self.fetch(f"{self.config.store_url}/v2/{path}/manifests/sha-{pin['commit']}", {"Accept": ", ".join((
                "application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json",
                "application/vnd.docker.distribution.manifest.v2+json"))}, method="HEAD")
            if status == 404:
                return f"the lab's registry has no {path} of {pin['commit'][:12]}"
            if status != 200:
                raise Away(f"store_{status}")
            if pin["digest"] and headers.get("Docker-Content-Digest") != pin["digest"]:
                return f"the lab's registry has another image of {pin['commit'][:12]} than the pin's digest"
            return "" if self._on_main(pin) else f"{pin['commit'][:12]} is not on the default branch of {pin['repo']}"
        if host != "ghcr.io" or pin["repo"] not in self.config.reads:
            return f"{pin['image'][:100]} is in no registry this broker can ask"
        main = self._github_json(f"/repos/{pin['repo']}").get("default_branch")
        runs = self._github_json(f"/repos/{pin['repo']}/actions/workflows/{pin['workflow']}/runs?status=success&head_sha={pin['commit']}&per_page=5")
        for run in runs.get("workflow_runs") or []:
            if run.get("head_sha") != pin["commit"] or run.get("conclusion") != "success" or run.get("event") not in BUILT_ON or not main or run.get("head_branch") != main:
                continue
            jobs = self._github_json(f"/repos/{pin['repo']}/actions/runs/{int(run['id'])}/jobs?per_page=50")
            for job in jobs.get("jobs") or []:
                if not str(job.get("name")).startswith(pin["job"]) or job.get("conclusion") != "success":
                    continue
                notes = self._github_json(f"/repos/{pin['repo']}/check-runs/{int(job['id'])}/annotations")
                said = {_pushed(str(note.get("message") or ""), pin["image"], pin["commit"]) for note in notes if note.get("title") == "lab-pin"}
                status, raw = self._github_read(f"/repos/{pin['repo']}/actions/jobs/{int(job['id'])}/logs") if not said - {""} else (0, b"")
                said.add(_pushed(raw.decode("utf-8", "replace"), pin["image"], pin["commit"]) if status == 200 else "")
                if pin["digest"] in said - {""} or not pin["digest"] and said - {""}:       # a pin without a digest: that something was pushed for this commit
                    return ""
        return f"no build of {pin['commit'][:12]} says it pushed {pin['digest'][:19] or 'it'}"

    def _on_main(self, pin: dict) -> bool:
        """Is the commit on its repository's default branch, wherever that lives now?"""
        repo = pin["repo"]
        if repo not in (*self.config.reads, self.config.repository):
            raise Away("not_its_repository")
        status, raw = self._send("GET", f"/repos/{repo}", None, forgereads.READER)
        home = json.loads(raw) if status == 200 else {}
        main = home.get("default_branch")
        if status != 200 or home.get("mirror") or not main:
            main = self._github_json(f"/repos/{repo}").get("default_branch")
            return bool(main) and self._github_json(f"/repos/{repo}/compare/{pin['commit']}...{urllib.parse.quote(main, safe='')}?per_page=1").get("status") in ("ahead", "identical")
        return self._contains(repo, pin["commit"], self._tip(repo, main))

    def _contains(self, repo: str, wanted: str, commit: str) -> bool:
        if repo not in (*self.config.reads, self.config.repository):
            raise Away("not_its_repository")
        if wanted == commit:
            return True
        # At the forge first: what `wanted` has and `commit` has not is nothing.
        status, raw = self._send("GET", f"/repos/{repo}/compare/{commit}...{wanted}", None, forgereads.READER)
        if status == 200:
            found = json.loads(raw)
            if type(found.get("total_commits")) is not int or "commits" not in found or not isinstance(found["commits"] or [], list):
                raise Away("forge_answer")
            return found["total_commits"] == 0 and not found.get("commits")
        if repo not in self.config.reads:
            raise Away(f"forge_{status}")
        return self._github_json(f"/repos/{repo}/compare/{wanted}...{commit}?per_page=1").get("status") in ("ahead", "identical")

    @staticmethod
    def _runs(entry: dict, snap: dict) -> str:
        """Why the lab does not run this pin everywhere it should, or '' (the infrastructure repository's lab_pins.py `workload_state`)."""
        def names(ref):
            return _digest_of(ref) == entry["digest"] if entry["digest"] else str(ref or "").endswith(f":sha-{entry['commit']}")
        if not entry["workloads"]:
            return "nothing in the lab runs it"
        for w in entry["workloads"]:
            key = f"{w['namespace']}/{w['name']}"
            found = (snap.get("deployments") or {}).get(key)
            if w["namespace"] in (snap.get("errors") or {}) or found is None or not names((found["containers"] or {}).get(w["container"])):
                return f"{key} is not on it yet"
            live = [p for p in found["pods"] if not p.get("deleting") and p.get("phase") not in ("Succeeded", "Failed")]
            on = [p for p in live if (c := p["containers"].get(w["container"])) and c.get("ready") and (names(c.get("imageID")) or names(c.get("image")))]
            if not found["replicas"] or not (len(on) == len(live) == found["replicas"] == found["updated"] == found["total"]) or (found.get("observedGeneration") or 0) < (found.get("generation") or 0):
                return f"{key} is still rolling to it"
        return ""


def landing(asked) -> dict | None:
    """The merge queue's question, held to its shape; None for anything else."""
    def text(value, shape):
        return isinstance(value, str) and shape.fullmatch(value) is not None
    words = re.compile(r"[\x20-\x7e]{0,100}")         # a job's name is any text: "Build (and on main, push) the image"
    if (not isinstance(asked, dict) or set(asked) != {"schema", "repo", "number", "sha", "pins", "entries"} or asked["schema"] != 1 or not text(asked["sha"], _SHA_RE)
            or not text(asked["repo"], re.compile(r"[A-Za-z0-9._-]{1,100}")) or not isinstance(asked["pins"], list) or not isinstance(asked["entries"], list)
            or not 0 < len(asked["pins"]) + len(asked["entries"]) <= 100):
        return None
    for pin in asked["pins"]:
        if (not isinstance(pin, dict) or not text(pin.get("source"), words) or not text(pin.get("repo"), _REPOSITORY_RE) or not text(pin.get("workflow"), _WORKFLOW_RE)
                or not text(pin.get("job"), words) or not text(pin.get("image"), _IMAGE_RE) or not text(pin.get("commit"), _SHA_RE) or not (pin.get("digest") == "" or text(pin.get("digest"), _DIGEST_RE))):
            return None
    for entry in asked["entries"]:
        if (not isinstance(entry, dict) or not text(entry.get("id"), words) or not text(entry.get("source"), words) or not text(entry.get("repo"), _REPOSITORY_RE)
                or not text(entry.get("contains"), _SHA_RE) or not text(entry.get("commit"), _SHA_RE) or entry.get("wait") not in ("pinned", "running")
                or not (entry.get("digest") == "" or text(entry.get("digest"), _DIGEST_RE)) or not isinstance(entry.get("workloads"), (list, tuple))
                or not all(isinstance(w, dict) and set(w) == {"namespace", "name", "container"} and all(text(v, _NAME_RE) for v in w.values()) for w in entry["workloads"])):
            return None
    return asked
