"""The tick keeper, for the account broker (docs/events.md, "The tick
keeper"; docs/security.md, "The events App").

The tick runs every few minutes, started by a chain of heartbeat runs in
GitHub Actions: each beat starts a tick, sleeps, then starts the next beat.
A beat that cannot start the next one (a rate limit, an outage) ends the
chain, and GitHub's own hourly `schedule:` of heartbeat.yml is the only
restarter inside GitHub, often hours late or never. This is one outside
GitHub, in the lab: for each business whose events configuration says
`tick_keeper: true` (off by default), it starts heartbeat.yml on the
control repository's default branch when no tick run has *started* for
GAP_SECONDS, while the repository variable AGENTS_ENABLED is `true`.

What it holds: the business's events App (`<events app dir>/<business>/
github_app_id`, `github_app_private_key`; the same files the hourly replay
of webhook deliveries reads). It finds the App's installation on the
control repository with the App's own JWT (`GET /repos/{repo}/installation`:
an installation that does not cover the control repository is
`not_installed`, and nothing is done), and mints an installation token for
that one repository with `actions: write` and `variables: read` and nothing
else, kept until near its end. It never mints for another repository.

Each pass, at most every READ_SECONDS a business:

  1. `GET .../actions/workflows/tick.yml/runs?per_page=3`: the newest run's
     `created_at`. A tick started within GAP_SECONDS: nothing more.
  2. `GET .../actions/variables/AGENTS_ENABLED`: anything but `true` (or
     no such variable) is the agents switched off: nothing is started.
  3. `GET .../actions/workflows/heartbeat.yml/runs?per_page=5`: a beat
     queued, waiting or running: it will start the tick; nothing more.
  4. Not within DISPATCH_SECONDS of its own last dispatch:
     `POST .../actions/workflows/heartbeat.yml/dispatches {"ref": <default
     branch>}`. The heartbeat's concurrency group keeps one chain: a beat
     that turns up beside a live one waits or is cancelled (heartbeat.yml).

A 403 or 429 from GitHub backs the business off until the reset the answer
names (`retry-after`, else `x-ratelimit-reset`), or BACKOFF_SECONDS when it
names none. Every pass that did something, and every refusal, is one log
line (`event: tick_keeper`); a dispatch is also one must-see line for the
founders' channel (`keeper.notice`, kind `tick_keeper`, once a day), which
the store sends as an alert. Never a token, a key or a JWT in a line.

broker.py starts it. Standard library, and `cryptography` through egress.py
for the App's RS256 signature.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

GITHUB_API = "https://api.github.com"
GAP_SECONDS = 15 * 60              # no tick started for this long: the chain is broken
READ_SECONDS = 5 * 60              # a business's runs are read at most this often
DISPATCH_SECONDS = 15 * 60         # at most one dispatch a business in this long
BACKOFF_SECONDS = 15 * 60          # a 403 or 429 that names no reset
NOT_READY_SECONDS = 60 * 60        # no App, no installation on the repository, permissions not granted
MAX_BACKOFF_SECONDS = 2 * 60 * 60
LOOP_SECONDS = 60
TOKEN_MARGIN = 600                 # mint again when a token has less than this left
HTTP_SECONDS = 15.0
PERMISSIONS = {"actions": "write", "variables": "read"}
TICK_WORKFLOW, BEAT_WORKFLOW, SWITCH = "tick.yml", "heartbeat.yml", "AGENTS_ENABLED"
# A heartbeat run in one of these is a beat that will start the tick.
BEAT_ALIVE = ("queued", "in_progress", "waiting", "pending", "requested")
APP_FILES = ("github_app_id", "github_app_private_key")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]{1,200}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{20,255}")


class Unreachable(Exception):
    pass


def _send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    """(status, headers with lower-case names, body up to 64 KiB). No proxy,
    no redirect; a network failure raises Unreachable."""
    from egress import _NoRedirect  # beside this file
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read(65536)
    except urllib.error.HTTPError as error:
        return error.code, {k.lower(): v for k, v in (error.headers or {}).items()}, error.read(65536)
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise Unreachable("github_unreachable") from error


def _iso(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def _parse_time(value) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(value)[:19] + "Z", "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, TypeError):
        return None


@dataclass
class Keep:
    """What the keeper remembers about one business, in memory only: a
    restart reads everything again, and may dispatch once more at most."""
    read_at: float = -1e12
    dispatched_at: float = -1e12
    backoff_until: float = 0.0
    installation: int = 0
    token: str = ""
    token_until: float = 0.0
    last: str = ""


class TickKeeper:
    """One thread for every business whose keeper is on. `repos` is
    {business: (control repository "owner/name", default branch)}, from the
    broker's own settings (the repository a business's tick proves it runs
    in). `notice(business, line, at)` sends the must-see line."""

    def __init__(self, repos: dict, app_dir: str, log, notice=None, send=_send, clock=time.time, sleep=None, jwt=None):
        self.repos = {b: (r, br) for b, (r, br) in repos.items() if _REPO_RE.fullmatch(r) and _BRANCH_RE.fullmatch(br)}
        self.app_dir, self.log, self.notice, self.send, self.clock = app_dir, log, notice, send, clock
        self._sleep = sleep or (lambda seconds: threading.Event().wait(seconds))
        self._jwt = jwt
        self.keep = {b: Keep() for b in self.repos}

    # ---- the loop

    def start(self) -> threading.Thread | None:
        if not self.repos:
            return None
        thread = threading.Thread(target=self.run, name="tick-keeper", daemon=True)
        thread.start()
        self.log(event="tick_keeper", result="keeping", businesses=sorted(self.repos))
        return thread

    def run(self) -> None:
        while True:
            for business in sorted(self.repos):
                try:
                    self.check(business)
                except Exception as error:  # noqa: BLE001 - one bad pass is a log line; the next tries again
                    self.log(event="tick_keeper", result="failed", business=business, reason=type(error).__name__[:40])
            self._sleep(LOOP_SECONDS)

    def check(self, business: str) -> str:
        """One pass for one business: what it found, as one word. Logs each
        result that differs from the last one, and every dispatch."""
        keep = self.keep[business]
        now = self.clock()
        if now < keep.backoff_until:
            return "backing_off"
        if now - keep.read_at < READ_SECONDS:
            return "not_yet"
        keep.read_at = now
        word, more = self._pass(business, keep, now)
        if word != keep.last or word in ("dispatched", "rate_limited", "forbidden"):
            self.log(event="tick_keeper", result=word, business=business, **more)
        keep.last = word
        return word

    def _pass(self, business: str, keep: Keep, now: float) -> tuple:
        repo, branch = self.repos[business]
        token, why = self._token(business, keep, now)
        if not token:
            keep.backoff_until = max(keep.backoff_until, now + NOT_READY_SECONDS) if why in (
                "no_app", "app_files", "app_key", "app_key_not_rsa", "not_installed", "not_granted") else keep.backoff_until
            return why, {}
        status, headers, raw = self._call(keep, "GET", f"/repos/{repo}/actions/workflows/{TICK_WORKFLOW}/runs?per_page=3", token, now)
        if status != 200:
            return self._refused(keep, "tick_runs", status, headers, now)
        runs = self._runs(raw)
        newest = max((t for t in (_parse_time(r.get("created_at")) for r in runs) if t is not None), default=None)
        if newest is not None and now - newest < GAP_SECONDS:
            return "ticking", {}
        since = {"last_tick": _iso(newest) if newest is not None else None}
        status, headers, raw = self._call(keep, "GET", f"/repos/{repo}/actions/variables/{SWITCH}", token, now)
        if status == 404:
            return "switched_off", since
        if status != 200:
            return self._refused(keep, "switch", status, headers, now)
        try:
            value = json.loads(raw).get("value")
        except (ValueError, AttributeError):
            value = None
        if value != "true":
            return "switched_off", since
        status, headers, raw = self._call(keep, "GET", f"/repos/{repo}/actions/workflows/{BEAT_WORKFLOW}/runs?per_page=5", token, now)
        if status != 200:
            return self._refused(keep, "beat_runs", status, headers, now)
        alive = [r for r in self._runs(raw) if r.get("status") in BEAT_ALIVE]
        if alive:
            return "beat_waiting", dict(since, beat=str(alive[0].get("status"))[:20])
        if now - keep.dispatched_at < DISPATCH_SECONDS:
            return "dispatched_lately", dict(since, dispatched=_iso(keep.dispatched_at))
        body = json.dumps({"ref": branch}, separators=(",", ":")).encode()
        status, headers, _raw = self._call(keep, "POST", f"/repos/{repo}/actions/workflows/{BEAT_WORKFLOW}/dispatches", token, now, body)
        if status != 204:
            return self._refused(keep, "dispatch", status, headers, now)
        keep.dispatched_at = now
        gap = int((now - newest) // 60) if newest is not None else None
        line = (f"The tick had stopped: no tick started for {gap} minutes. The lab started the heartbeat again." if gap is not None else
                "The tick had stopped: no tick started lately. The lab started the heartbeat again.")
        if self.notice is not None:
            try:
                self.notice(business, line[:160], now)
            except Exception as error:  # noqa: BLE001 - the dispatch stands; the notice is a log line
                self.log(event="tick_keeper", result="notice_failed", business=business, reason=type(error).__name__[:40])
        return "dispatched", dict(since, minutes=gap, ref=branch)

    def _runs(self, raw: bytes) -> list:
        try:
            runs = json.loads(raw).get("workflow_runs")
        except (ValueError, AttributeError):
            return []
        return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []

    def _refused(self, keep: Keep, step: str, status: int, headers: dict, now: float) -> tuple:
        """A read or the dispatch GitHub did not answer with what was asked:
        403 and 429 back off until the reset the answer names."""
        if status in (403, 429):
            until = self._reset(headers, now)
            keep.backoff_until = max(keep.backoff_until, until)
            limited = status == 429 or headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
            if not limited:
                keep.token, keep.token_until = "", 0.0    # a permission refused: mint again after the wait
            return ("rate_limited" if limited else "forbidden"), {"step": step, "status": status, "until": _iso(keep.backoff_until)}
        if status == 401:
            keep.token, keep.token_until = "", 0.0
        return "github_failed", {"step": step, "status": status}

    @staticmethod
    def _reset(headers: dict, now: float) -> float:
        after = headers.get("retry-after", "")
        if re.fullmatch(r"[0-9]{1,6}", str(after)):
            return now + min(int(after), MAX_BACKOFF_SECONDS)
        reset = headers.get("x-ratelimit-reset", "")
        if re.fullmatch(r"[0-9]{9,11}", str(reset)) and int(reset) > now:
            return min(float(reset), now + MAX_BACKOFF_SECONDS)
        return now + BACKOFF_SECONDS

    def _call(self, keep: Keep, method: str, path: str, token: str, now: float, body: bytes | None = None) -> tuple:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "agent-broker"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            return self.send(method, GITHUB_API + path, headers, body, HTTP_SECONDS)
        except Unreachable:
            return 0, {}, b""

    # ---- the token

    def _read(self, business: str, name: str, limit: int) -> bytes | None:
        try:
            with open(os.path.join(self.app_dir, business, name), "rb") as handle:
                raw = handle.read(limit + 1)
        except OSError:
            return None
        return raw.strip() if 0 < len(raw) <= limit else None

    def _token(self, business: str, keep: Keep, now: float) -> tuple:
        """(the installation token for the control repository, why not)."""
        if keep.token and keep.token_until - now > TOKEN_MARGIN:
            return keep.token, "cached"
        app_id, key = self._read(business, APP_FILES[0], 64), self._read(business, APP_FILES[1], 16384)
        if app_id is None or key is None:
            return "", "no_app"
        if not re.fullmatch(rb"[1-9][0-9]{0,15}", app_id):
            return "", "app_files"
        try:
            if self._jwt is not None:
                jwt = self._jwt(app_id.decode(), key, now)
            else:
                from egress import MintError, app_jwt  # beside this file; needs `cryptography`
                try:
                    jwt = app_jwt(app_id.decode(), key, now)
                except MintError as error:
                    return "", error.reason
        except (ValueError, TypeError):
            return "", "app_key"
        key = None
        repo = self.repos[business][0]
        if not keep.installation:
            status, headers, raw = self._call(keep, "GET", f"/repos/{repo}/installation", jwt, now)
            if status == 404:
                return "", "not_installed"
            if status != 200:
                word, _more = self._refused(keep, "installation", status, headers, now)
                return "", word
            try:
                number = json.loads(raw).get("id")
            except (ValueError, AttributeError):
                number = None
            if not isinstance(number, int) or isinstance(number, bool) or not 0 < number < 10 ** 15:
                return "", "github_answer"
            keep.installation = number
        body = json.dumps({"repositories": [repo.split("/", 1)[1]], "permissions": PERMISSIONS}, separators=(",", ":")).encode()
        status, headers, raw = self._call(keep, "POST", f"/app/installations/{keep.installation}/access_tokens", jwt, now, body)
        if status == 404:
            keep.installation = 0
            return "", "not_installed"
        if status == 422:
            # The installation has not accepted Actions write and Variables read
            # (an App made before them: its owner approves the update once).
            return "", "not_granted"
        if status != 201:
            word, _more = self._refused(keep, "mint", status, headers, now)
            return "", word
        try:
            answer = json.loads(raw)
            token, expires = answer["token"], _parse_time(answer["expires_at"])
        except (ValueError, KeyError, TypeError):
            return "", "github_answer"
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token) or expires is None:
            return "", "github_answer"
        keep.token, keep.token_until = token, expires
        return token, "minted"


def notice_event(line: str, at: float) -> dict:
    """The must-see line for the founders' channel: a `keeper.notice` of kind
    `tick_keeper` in `keeper:cards`, keyed by the day (the store sends it as
    an alert, once a day: sessions/keeping.py)."""
    date = _iso(at)[:10]
    return {"type": "keeper.notice", "session": {"anchor": "keeper:cards", "kind": "keeper", "title": "The card keeper"},
            "occurred_at": _iso(at), "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "keeper", "key": f"keeper/notice/tick_keeper/{date}"}, "class": "index",
            "payload": {"kind": "tick_keeper", "date": date, "line": line[:160]}}


def repos_of(settings, keepers) -> dict:
    """{business: (control repository, default branch)} for the businesses
    whose keeper is on, from the broker's settings."""
    return {b.name: (b.repository, b.default_branch) for b in settings.businesses if b.name in set(keepers)}
