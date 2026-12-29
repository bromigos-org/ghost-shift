#!/usr/bin/env python3
"""The shift controller: the tick as a long-running service in the lab, one per
company (docs/shift-controller.md; architecture P2, control#2828).

    python3 scripts/controller.py            # the image's entrypoint, settings from the environment
    python3 scripts/controller.py --once     # one pass, then stop (a check by hand in the pod)

Each pass is described in docs/shift-controller.md ("What it is"). It holds no
GitHub App key and no Actions identity: the broker checks the pod's projected
ServiceAccount token (AGENT_IDENTITY_FILE) and mints its token.

Settings (environment): SHIFT_COMPANY, SHIFT_MODE (shadow), SHIFT_CONTROL_REPO
(owner/repo), SHIFT_BRANCH (main), AGENT_BROKER_URL (its main port), SHIFT_WAKE_URL
(its wake port), AGENT_IDENTITY_FILE, SHIFT_STATE_DIR (/state), SHIFT_RESYNC_SECONDS
(600), SHIFT_FLOOR (0.3 of the hour's allowance), SHIFT_HEALTH_PORT (8081), and
AGENT_ACCOUNT_COUNT for the planner, as tick.yml gives it. SHIFT_FORGE (github, or forgejo:
the code from the lab's forge at SHIFT_FORGE_URL, with SHIFT_FORGE_TOKEN_FILE's read token if any).

Standard library only.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
# By name: `http` below is this file's own request function, and a module-level
# `import http.server` is shadowed by it (2026-12-13: the lab's pod crash-looped
# at serve_health, AttributeError: 'function' object has no attribute 'server').
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GITHUB_API = "https://api.github.com"
MODES = ("shadow",)
FORGES = ("github", "forgejo")
WAKE_WAIT = 240                       # the broker's longest hold (broker.py WAKE_WAIT_MAX_SECONDS)
FOLD_SECONDS = 120                    # rings within this of a pass are folded into the next
PLAN_TIMEOUT = 15 * 60                # the tick's own job limit, kept as a cap per pass
FETCH_TIMEOUT = 5 * 60
BACKOFF = (30, 60, 120, 300, 600)
HEALTHY_SECONDS = 30 * 60             # a pass (fetch, plan) is capped below this; waiting beats every few minutes
MAX_TARBALL = 64 * 1024 * 1024
MAX_ARTIFACT = 32 * 1024 * 1024
TIMEOUT = 30
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
_TOKEN_RE = re.compile(r"[!-~]{8,4096}")


class Stop(Exception):
    """Why a pass ends without a plan: a word for the log line."""

    def __init__(self, outcome: str, words: str = "", wait: float | None = None):
        super().__init__(words or outcome)
        self.outcome, self.words, self.wait = outcome, words, wait


@dataclass(frozen=True)
class Settings:
    company: str
    mode: str
    repo: str
    branch: str
    broker: str
    wake: str
    identity_file: str
    state: str
    resync: int = 600
    floor: float = 0.3
    health_port: int = 8081
    accounts: str = ""
    forge: str = "github"            # where the control repository's code is read: github, or forgejo (the lab's forge)
    forge_url: str = ""              # forgejo: its in-cluster address
    forge_token_file: str = ""       # forgejo: a read token's file, or none for a repository the lab may read

    @staticmethod
    def from_env(environ=os.environ) -> "Settings":
        def get(name, default=""):
            return (environ.get(name) or default).strip()
        company, mode, repo, branch = get("SHIFT_COMPANY"), get("SHIFT_MODE", "shadow"), get("SHIFT_CONTROL_REPO"), get("SHIFT_BRANCH", "main")
        broker, wake = get("AGENT_BROKER_URL").rstrip("/"), get("SHIFT_WAKE_URL").rstrip("/")
        checks = ((_NAME_RE.fullmatch(company), "SHIFT_COMPANY: the business's name"), (mode in MODES, f"SHIFT_MODE: one of {', '.join(MODES)}"),
                  (_REPO_RE.fullmatch(repo), "SHIFT_CONTROL_REPO: owner/repo"),
                  (re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", branch), "SHIFT_BRANCH: a branch name"),
                  (_URL_RE.fullmatch(broker), "AGENT_BROKER_URL: http://host:port"), (_URL_RE.fullmatch(wake), "SHIFT_WAKE_URL: http://host:port"))
        problems = [words for ok, words in checks if not ok]
        try:
            resync, floor, port = int(get("SHIFT_RESYNC_SECONDS", "600")), float(get("SHIFT_FLOOR", "0.3")), int(get("SHIFT_HEALTH_PORT", "8081"))
        except ValueError:
            resync, floor, port = 0, -1.0, 0
        if not 60 <= resync <= 3600:
            problems.append("SHIFT_RESYNC_SECONDS: 60 to 3600")
        if not 0 <= floor < 1:
            problems.append("SHIFT_FLOOR: 0 to below 1")
        if not 1 <= port <= 65535:
            problems.append("SHIFT_HEALTH_PORT: a port")
        forge, forge_url = get("SHIFT_FORGE", "github"), get("SHIFT_FORGE_URL").rstrip("/")
        if forge not in FORGES:
            problems.append(f"SHIFT_FORGE: one of {', '.join(FORGES)}")
        if forge == "forgejo" and not _URL_RE.fullmatch(forge_url):
            problems.append("SHIFT_FORGE_URL: the forge's http(s)://host:port")
        if problems:
            raise SystemExit("shift controller: " + "; ".join(problems))
        return Settings(company, mode, repo, branch, broker, wake, get("AGENT_IDENTITY_FILE", "/var/run/secrets/shift/token"),
                        get("SHIFT_STATE_DIR", "/state"), resync, floor, port, get("AGENT_ACCOUNT_COUNT"), forge, forge_url, get("SHIFT_FORGE_TOKEN_FILE"))


def log(**fields) -> None:
    """One JSON line. Never a token: nothing here is given one to print."""
    print(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **fields}, sort_keys=True), flush=True)


# ------------------------------------------------------------------ HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def http(method: str, url: str, headers: dict | None = None, body: bytes | None = None, timeout: float = TIMEOUT, limit: int = 4 * 1024 * 1024) -> tuple:
    """(status, headers, body). No proxy and no redirect: a bearer goes only where it was meant to."""
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}, **{"User-Agent": "shift-controller"}))
    try:
        with _OPENER.open(request, timeout=timeout) as answer:
            return answer.status, dict(answer.headers.items()), answer.read(limit + 1)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()) if error.headers else {}, error.read(65536)


def _header(headers: dict, name: str) -> str:
    return next((v for k, v in headers.items() if k.lower() == name.lower()), "")


@dataclass
class Broker:
    settings: Settings
    send: object = http

    def _bearer(self) -> str:
        try:
            with open(self.settings.identity_file, encoding="ascii") as handle:
                value = handle.read(8192).strip()
        except (OSError, UnicodeDecodeError):
            raise Stop("no_identity", "the pod's projected token is missing") from None
        if not _TOKEN_RE.fullmatch(value):
            raise Stop("no_identity", "the pod's projected token is not a token")
        return value

    def token(self) -> dict:
        status, _headers, raw = self.send("POST", f"{self.settings.broker}/v1/controller/token",
                                          {"Authorization": f"Bearer {self._bearer()}", "Accept": "application/json"}, b"")
        try:
            answer = json.loads(raw) if raw else {}
        except ValueError:
            answer = {}
        if status != 200 or not isinstance(answer.get("token"), str) or not _TOKEN_RE.fullmatch(answer["token"]):
            reason = answer.get("reason") if isinstance(answer.get("reason"), str) else ""
            raise Stop("no_token", f"the broker gave no read token ({status} {reason[:60]})".strip())
        return answer

    def wait(self, seconds: int) -> tuple:
        """(woken, reasons). A broker that does not answer: (False, ()) after a short pause."""
        body = json.dumps({"wait": max(0, min(WAKE_WAIT, int(seconds)))}).encode()
        try:
            status, _headers, raw = self.send("POST", f"{self.settings.wake}/v1/wake", {"Authorization": f"Bearer {self._bearer()}",
                                                                                         "Content-Type": "application/json"}, body,
                                              timeout=WAKE_WAIT + 15)
            answer = json.loads(raw) if status == 200 else {}
        except (OSError, ValueError, Stop):
            return False, ()
        return bool(answer.get("wake")), tuple(r for r in answer.get("because") or () if isinstance(r, str))[:8]


# ------------------------------------------------------------------ GitHub, conditional

@dataclass
class GitHub:
    """The few reads the controller makes itself, each conditional: a 304 is free."""
    token: str = ""
    send: object = http
    etags: dict = field(default_factory=dict)       # url -> (etag, body)
    counted: int = 0

    def headers(self, accept: str = "application/vnd.github+json") -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}

    def get(self, path: str, accept: str = "application/vnd.github+json") -> tuple:
        """(status, body); a 304 answers the kept body with status 200."""
        url = GITHUB_API + path
        headers = self.headers(accept)
        kept = self.etags.get((url, accept))
        if kept:
            headers["If-None-Match"] = kept[0]
        status, answer_headers, raw = self.send("GET", url, headers)
        if status == 304 and kept:
            return 200, kept[1]
        if status != 304:
            self.counted += 1
        etag = _header(answer_headers, "ETag")
        if status == 200 and etag and len(raw) <= 1024 * 1024:
            self.etags[(url, accept)] = (etag, raw)
        return status, raw

    def allowance(self) -> tuple:
        """(remaining, limit, reset) of the token's core allowance; /rate_limit is never counted."""
        status, _headers, raw = self.send("GET", GITHUB_API + "/rate_limit", self.headers())
        try:
            core = json.loads(raw)["resources"]["core"]
            return int(core["remaining"]), int(core["limit"]), int(core["reset"])
        except (ValueError, KeyError, TypeError):
            raise Stop("no_allowance_reading", f"GitHub's /rate_limit answered {status}") from None

    def download(self, path: str, limit: int) -> bytes:
        """A tarball or an artifact: GitHub answers 302 to storage, which is fetched without the token."""
        status, headers, raw = self.send("GET", GITHUB_API + path, self.headers(), timeout=120, limit=limit)
        self.counted += 1
        if status in (301, 302, 303, 307, 308):
            location = _header(headers, "Location")
            if not location.startswith("https://"):
                raise Stop("download_failed", "GitHub's redirect was not https")
            status, _headers, raw = self.send("GET", location, {}, timeout=120, limit=limit)
        if status != 200 or len(raw) > limit:
            raise Stop("download_failed", f"{path.split('?')[0]} answered {status}")
        return raw


# ------------------------------------------------------------------ the control repository's code

class Forgejo:
    """The control repository's code from the lab's forge (Forgejo's API, Gitea's v1): its branch's
    head and that commit's archive, so a pass reads no GitHub call for its code. Planning is GitHub's
    or the forge's by the control repository's own scripts, not by this."""

    def __init__(self, settings: Settings, send=http):
        self.settings, self.send, self.counted = settings, send, 0

    def headers(self) -> dict:
        if not self.settings.forge_token_file:
            return {}
        with open(self.settings.forge_token_file, encoding="ascii") as handle:
            token = handle.read().strip()
        if not _TOKEN_RE.fullmatch(token):
            raise Stop("no_code", "the forge's token file holds no token")
        return {"Authorization": f"token {token}"}

    def api(self, path: str) -> str:
        return f"{self.settings.forge_url}/api/v1/repos/{self.settings.repo}{path}"

    def head(self) -> str:
        status, _headers, raw = self.send("GET", self.api(f"/branches/{urllib.parse.quote(self.settings.branch, safe='')}"), self.headers())
        try:
            sha = json.loads(raw)["commit"]["id"] if status == 200 else ""
        except (ValueError, KeyError, TypeError):
            sha = ""
        if not _SHA_RE.fullmatch(str(sha)):
            raise Stop("no_code", f"the forge's head of {self.settings.branch} could not be read ({status})")
        return sha

    def archive(self, sha: str) -> bytes:
        status, _headers, raw = self.send("GET", self.api(f"/archive/{sha}.tar.gz"), self.headers(), timeout=120, limit=MAX_TARBALL)
        if status != 200 or len(raw) > MAX_TARBALL:
            raise Stop("download_failed", f"the forge's archive of {sha[:12]} answered {status}")
        return raw


def code_head(gh: GitHub, settings: Settings) -> str:
    status, raw = gh.get(f"/repos/{settings.repo}/commits/{urllib.parse.quote(settings.branch, safe='')}", "application/vnd.github.sha")
    sha = raw.decode("ascii", "replace").strip() if status == 200 else ""
    if not _SHA_RE.fullmatch(sha):
        raise Stop("no_code", f"the head of {settings.branch} could not be read ({status})")
    return sha


def unpack(tarball: bytes, into: str) -> None:
    """The repository's files from GitHub's tarball, its one top folder stripped, as data only."""
    os.makedirs(into)
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
        members = []
        for member in archive.getmembers():
            parts = member.name.split("/", 1)
            if len(parts) < 2 or not parts[1]:
                continue
            member.name = parts[1]
            members.append(member)
        archive.extractall(into, members=members, filter="data")


def ensure_code(gh: GitHub, settings: Settings, forge: Forgejo | None = None) -> tuple:
    """(the code's folder, its sha): the default branch's head, unpacked once per head, from
    GitHub or, with `forge`, from the lab's forge."""
    sha = forge.head() if forge else code_head(gh, settings)
    root = os.path.join(settings.state, "code")
    here = os.path.join(root, sha)
    if not os.path.isfile(os.path.join(here, "scripts", "plan.py")):
        partial = here + ".partial"
        shutil.rmtree(partial, ignore_errors=True)
        unpack(forge.archive(sha) if forge else gh.download(f"/repos/{settings.repo}/tarball/{sha}", MAX_TARBALL), partial)
        if not os.path.isfile(os.path.join(partial, "scripts", "plan.py")):
            shutil.rmtree(partial, ignore_errors=True)
            raise Stop("no_code", f"{sha[:12]} has no scripts/plan.py")
        shutil.rmtree(here, ignore_errors=True)
        os.rename(partial, here)
    for old in os.listdir(root):
        if old != sha:
            shutil.rmtree(os.path.join(root, old), ignore_errors=True)
    return here, sha


# ------------------------------------------------------------------ the store, then the plan

def ledgers_state(path: str, wanted) -> tuple:
    """(why the store is down, or '', the ledgers it has no complete copy of).
    Down: the fetch failed, or any ledger or the runs could not be fetched.
    The pass then waits and reads nothing from GitHub. A ledger the store
    holds without a complete copy yet is read from GitHub by Plan, as the
    tick does: the log names it."""
    try:
        with open(path, encoding="ascii") as handle:
            document = json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return "the store's ledgers could not be fetched", []
    parts = document.get("ledgers") if isinstance(document, dict) else None
    if not isinstance(parts, dict):
        return "the store's ledgers file has no ledgers", []
    missing = sorted(name for name in wanted if not isinstance(parts.get(name), dict))
    if missing:
        return "the store did not answer for " + ", ".join(missing[:6]), []
    if not isinstance(document.get("runs"), dict):
        return "the store's runs were not fetched", []
    return "", sorted(name for name in wanted if not isinstance(parts[name].get("complete"), dict))


def store_ledgers(code: str, env: dict) -> tuple:
    """The ledger names the checkout's store keeps and its fetch brings (its
    agentlib/ledgerstore.py LEDGERS, less NOT_FETCHED)."""
    try:
        done = subprocess.run([sys.executable, "-c", "import json, sys; sys.path.insert(0, 'scripts'); from agentlib import ledgerstore; "
                               "print(json.dumps(sorted(set(ledgerstore.LEDGERS) - set(getattr(ledgerstore, 'NOT_FETCHED', ())))))"], cwd=code, env=env, capture_output=True, text=True, timeout=60,
                              check=False)
        names = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        names = None
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise Stop("no_code", "the checkout's ledger list could not be read")
    return tuple(names)


@dataclass
class Pass:
    number: int
    work: str
    env: dict

    def run(self, code: str, args: list, timeout: int, extra: dict | None = None) -> int:
        """One of the checkout's scripts, its output into this pass's log file (it holds private titles: never the pod's log)."""
        out = os.path.join(self.work, "pass.log")
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(f"$ {' '.join(args)}\n")
            handle.flush()
            try:
                done = subprocess.run([sys.executable, *args], cwd=code, env=dict(self.env, **(extra or {})), stdout=handle, stderr=subprocess.STDOUT,
                                      timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                handle.write(f"(stopped after {timeout} s)\n")
                return 124
        return done.returncode


# ------------------------------------------------------------------ shadow: the tick's plan beside ours

def decision_key(action: dict) -> str:
    """kind:where of one decision, the way plan.py's summary names it."""
    kind = str(action.get("type") or "?")
    if kind in ("schedule", "schedule_event_line"):
        where = action.get("id")
    elif kind == "file_tracker_item":
        where = f"{action.get('kind')} {(action.get('item') or {}).get('key')}"
    elif kind in ("propose_admin", "relane", "lane_moved", "triage", "make_act"):
        where = action.get("key")
    elif kind == "edit_schedule":
        detail = action.get("detail") or {}
        where = detail.get("new_id") or detail.get("job")
    else:
        where = f"{action.get('repo')}#{action.get('pr') or action.get('number') or action.get('issue')}"
    return f"{kind}:{where}"


def decisions(plan: dict) -> set:
    return {decision_key(a) for a in plan.get("actions") or [] if isinstance(a, dict)}


def compare(ours: dict, theirs: dict) -> dict:
    mine, tick = decisions(ours), decisions(theirs)
    return {"same": len(mine & tick), "only_controller": sorted(mine - tick)[:40], "only_tick": sorted(tick - mine)[:40]}


def tick_plan(gh: GitHub, settings: Settings, after: int) -> tuple:
    """(run id, the plan) of the newest successful tick on the default branch
    newer than `after`; (after, None) when there is none."""
    status, raw = gh.get(f"/repos/{settings.repo}/actions/workflows/tick.yml/runs?branch={urllib.parse.quote(settings.branch)}&status=success&per_page=1")
    try:
        run = (json.loads(raw).get("workflow_runs") or [None])[0] if status == 200 else None
    except ValueError:
        run = None
    if not isinstance(run, dict) or not isinstance(run.get("id"), int) or run["id"] <= after:
        return after, None
    status, raw = gh.get(f"/repos/{settings.repo}/actions/runs/{run['id']}/artifacts?name=cycle-plan")
    try:
        artifact = (json.loads(raw).get("artifacts") or [None])[0] if status == 200 else None
    except ValueError:
        artifact = None
    if not isinstance(artifact, dict) or not isinstance(artifact.get("id"), int) or artifact.get("expired"):
        return run["id"], None
    archive = gh.download(f"/repos/{settings.repo}/actions/artifacts/{artifact['id']}/zip", MAX_ARTIFACT)
    with zipfile.ZipFile(io.BytesIO(archive)) as packed:
        names = [n for n in packed.namelist() if n.endswith("cycle-plan.json")]
        if not names or packed.getinfo(names[0]).file_size > MAX_ARTIFACT:
            return run["id"], None
        kept = json.loads(packed.read(names[0]))
    plan = kept.get("plan") if isinstance(kept, dict) else None
    return run["id"], plan if isinstance(plan, dict) else None


# ------------------------------------------------------------------ the loop

@dataclass
class Controller:
    settings: Settings
    broker: Broker
    gh: GitHub = field(default_factory=GitHub)
    clock: object = time.time
    last_turn: float = 0.0
    token_until: float = 0.0
    compared_run: int = 0
    started: float = 0.0
    beat: float = 0.0
    tally: dict = field(default_factory=lambda: {"passes": 0, "ok": 0, "calls": []})
    forge: Forgejo | None = None

    def __post_init__(self):
        if self.forge is None and self.settings.forge == "forgejo":
            self.forge = Forgejo(self.settings)

    def env(self, work: str, number: int) -> dict:
        s = self.settings
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": work, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                "AGENT_BROKER_URL": s.broker, "AGENT_IDENTITY_FILE": s.identity_file, "AGENT_BROKER_PATIENCE": "60",
                "GITHUB_REPOSITORY": s.repo, "GITHUB_RUN_ID": str(number), "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "shift-controller",
                "GITHUB_OUTPUT": os.path.join(work, "output.txt"), "GITHUB_STEP_SUMMARY": os.path.join(work, "summary.md"),
                "AGENT_ACCOUNT_COUNT": s.accounts, "AGENT_PACE": "controller", "SHIFT_MODE": s.mode}

    def refresh_token(self) -> None:
        if self.gh.token and self.token_until - self.clock() > 600:
            return
        answer = self.broker.token()
        self.gh.token = answer["token"]
        until = answer.get("expires_at")
        self.token_until = float(until) if isinstance(until, (int, float)) and not isinstance(until, bool) else self.clock() + 1800

    def one_pass(self, woke: str) -> dict:
        s = self.settings
        number = int(self.clock())
        work = os.path.join(s.state, "work")
        os.makedirs(work, exist_ok=True)
        for name in ("plan.json", "ledgers.json", "plan-cost.json", "output.txt", "summary.md", "pass.log"):
            try:
                os.remove(os.path.join(work, name))
            except FileNotFoundError:
                pass
        started, before = self.clock(), self.gh.counted
        self.beat = started
        line = {"event": "shift_pass", "company": s.company, "mode": s.mode, "woke": woke, "pass": number}
        try:
            self.refresh_token()
            remaining, limit, reset = self.gh.allowance()
            line.update(allowance=remaining, allowance_limit=limit)
            if remaining < s.floor * limit:
                raise Stop("deferred", f"{remaining} of {limit} left, under the floor, until the reset", max(60.0, reset - self.clock()))
            code, sha = ensure_code(self.gh, s, self.forge)
            line["code"] = sha[:12]
            run = Pass(number, work, self.env(work, number))
            # The store first: without every ledger's copy, nothing is planned and GitHub is not read instead.
            run.run(code, ["scripts/ledgers_fetch.py", "fetch", os.path.join(work, "ledgers.json")], FETCH_TIMEOUT)
            why, incomplete = ledgers_state(os.path.join(work, "ledgers.json"), store_ledgers(code, run.env))
            if why:
                raise Stop("store_down", why)
            if incomplete:
                line["no_complete_copy"] = incomplete
            code_done = run.run(code, ["scripts/plan.py", "--out", os.path.join(work, "plan.json"), "--ledgers", os.path.join(work, "ledgers.json")],
                                PLAN_TIMEOUT, {"GH_TOKEN": self.gh.token})
            kept = os.path.join(work, "plan-kept.json")
            if os.path.exists(kept):
                os.replace(kept, os.path.join(work, "plan-kept-in.json"))
            cost = _json_file(os.path.join(work, "plan-cost.json"))
            line.update(calls=cost.get("calls"), plan_outcome=cost.get("outcome"), plan_seconds=cost.get("seconds"))
            plan = _json_file(os.path.join(work, "plan.json"))
            if code_done != 0 or not plan:
                raise Stop("failed", f"Plan ended {code_done} with {'a' if plan else 'no'} plan")
            line.update(outcome="ok", decisions=len(plan.get("actions") or []))
            # The open-ticket rule, every pass: ready tickets nothing moves and no wait explains (planner `unexplained`).
            unexplained = [f"{u.get('repo')}#{u.get('issue')}" for u in plan.get("unexplained") or [] if isinstance(u, dict)]
            line.update(unexplained=len(unexplained), **({"unexplained_first": unexplained[:5]} if unexplained else {}))
            if s.mode == "shadow":
                line.update(self.shadow(plan))
        except Stop as stop:
            line.update(outcome=stop.outcome, why=stop.words[:300])
            line["_wait"] = stop.wait
        except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as error:
            line.update(outcome="failed", why=f"{type(error).__name__}: {str(error)[:200]}")
        line.update(seconds=round(self.clock() - started, 1), controller_calls=self.gh.counted - before)
        self.tally["passes"] += 1
        if line.get("outcome") == "ok":
            self.tally["ok"] += 1
            if isinstance(line.get("calls"), int) and line.get("plan_outcome") == "ok":
                self.tally["calls"] = (self.tally["calls"] + [line["calls"]])[-200:]
        line.update(ok_share=round(self.tally["ok"] / self.tally["passes"], 3),
                    median_calls=statistics.median(self.tally["calls"]) if self.tally["calls"] else None)
        self.last_turn = self.clock()
        return line

    def shadow(self, plan: dict) -> dict:
        try:
            run, theirs = tick_plan(self.gh, self.settings, self.compared_run)
        except (Stop, OSError, ValueError, zipfile.BadZipFile) as error:
            return {"tick": None, "compare": f"not read: {type(error).__name__}"}
        if theirs is None:
            return {"tick": run or None, "compare": "no newer tick plan"}
        self.compared_run = run
        return {"tick": run, **compare(plan, theirs)}

    def run_forever(self, once: bool = False) -> None:
        woke, backoff = "start", 0
        while True:
            line = self.one_pass(woke)
            wait = line.pop("_wait", None)
            log(**line)
            if once:
                return
            if line["outcome"] == "ok":
                backoff = 0
            elif wait is None:
                wait = BACKOFF[min(backoff, len(BACKOFF) - 1)]
                backoff += 1
            woke = self.wait_for_reason(wait)

    def wait_for_reason(self, wait: float | None) -> str:
        """`event` for a ring, `resync` when the light resync is due; rings
        within FOLD_SECONDS of the pass wait for that much."""
        deadline = self.clock() + (wait if wait is not None else self.settings.resync)
        earliest = self.last_turn + FOLD_SECONDS
        while True:
            now = self.beat = self.clock()
            if now >= deadline:
                return "resync"
            woken, _because = self.broker.wait(int(min(WAKE_WAIT, deadline - now)))
            if woken and wait is None:
                pause = earliest - self.clock()
                if pause > 0:
                    time.sleep(pause)
                return "event"
            if not woken and self.clock() < deadline and self.clock() - now < 1:
                time.sleep(5)        # a broker that answers at once without a ring: not a busy loop


def _json_file(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            found = json.load(handle)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def serve_health(controller: Controller, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:  # noqa: S104 - the kubelet's probe, inside the pod's network policy
    """/healthz on `port` (0: any free one), in a thread of its own; the server, to stop it."""
    class Health(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the standard library's name
            alive = controller.clock() - (controller.beat or controller.started) < HEALTHY_SECONDS
            code = 200 if self.path == "/healthz" and alive else (503 if self.path == "/healthz" else 404)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok" if code == 200 else "stale"}).encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer((host, port), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args not in ([], ["--once"]):
        print(__doc__)
        return 2
    settings = Settings.from_env()
    os.makedirs(settings.state, exist_ok=True)
    controller = Controller(settings, Broker(settings), started=time.time())
    if not args:
        serve_health(controller, settings.health_port)
    log(event="shift_start", company=settings.company, mode=settings.mode, repo=settings.repo, branch=settings.branch)
    controller.run_forever(once=bool(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
