"""The lab forge's sync (docs/events.md, "The lab forge"; lab-infra
docs/forgejo.md; architecture "Less GitHub, fewer waits", section 9, F2).

A business whose events entry names `forge` (its lab forge's API,
http://forgejo-http.forgejo-<business>.svc.cluster.local:3000) has the
forge's copy of every repository the git mirror is woken for (mirrorwake.py)
pulled from the git mirror soon after: POST /api/v1/repos/<repo>/mirror-sync,
as the forge's engine account. So the forge follows GitHub in about a
minute instead of its own 10-minute interval, with no GitHub call: the forge
pulls from the lab's git mirror, never from GitHub.

Where the ghosts' work is on too (`forge_work`), the forge's working copy
(`<owner>-work/<name>`, a fork of that mirror) is then brought along, looked
at FOLLOW_SECONDS after the ask, because the forge pulls in its own time
(GET, then POST .../sync_fork, a fast-forward inside the forge). So its main is
GitHub's within a minute or two, where the lab merge queue lands (control#2863),
and not at the mirrors Job's next quarter of an hour. A working copy whose main
has a commit GitHub's has not cannot follow. For a moment that is how a change
lands (on the forge, then on GitHub); still so at the last look it is
`diverged`, one log line each time.

Off unless the entry names `forge`. The account is the forge's generated
`forgejo-engine` Secret, read by the lab's secret store into
`<BROKER_FORGE_DIR>/<business>/{username,password}` (lab-infra: the forge's
"engine's door"); without it a sync is skipped with one log line.

Never on the event's path: a sync is queued with the time it is due (the
git mirror fetches first), one thread per broker sends them, a repository
already queued is not queued twice, and a forge that is away costs one log
line, never a retry (its own interval catches up). The repository's name and
the account go to the forge, and nowhere else.

Standard library only.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import threading
import time

__all__ = ["ForgeSyncer", "url_ok", "account", "DELAY_SECONDS", "FOLLOW_SECONDS", "WORK_SUFFIX"]

# How long after the event the forge is asked: the git mirror's fetch (woken
# at the same moment) usually ends well within it.
DELAY_SECONDS = 45
# How long after the ask the working copy is looked at: each in turn, until it has followed.
FOLLOW_SECONDS = (10, 30, 90)
WORK_SUFFIX = "-work"       # the working copies' owner on the forge (forgetokens.py)
MAX_ANSWER = 64 * 1024
MAX_QUEUED = 500
TIMEOUT_SECONDS = 10
_NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,38}")
_PASSWORD_RE = re.compile(r"[!-~]{16,4096}")


def url_ok(business: str, url) -> bool:
    """The business's own forge's API, in the cluster, and nothing else."""
    return isinstance(url, str) and re.fullmatch(
        rf"http://forgejo-http\.forgejo-{re.escape(business)}\.svc(\.cluster\.local)?:3000", url) is not None


def account(forge_dir: str, business: str) -> tuple | None:
    """(username, password) of the forge's engine account, or None."""
    if not forge_dir:
        return None
    try:
        values = []
        for name in ("username", "password"):
            with open(os.path.join(forge_dir, business, name), "rb") as handle:
                values.append(handle.read(8192).decode("ascii").strip())       # a pod's token too (forgedoor.py)
    except (OSError, UnicodeDecodeError):
        return None
    user, password = values
    return (user, password) if _NAME_RE.fullmatch(user) and _PASSWORD_RE.fullmatch(password) else None


class ForgeSyncer:
    """Asks each business's forge to sync a repository, one at a time, from
    its own thread, each no sooner than DELAY_SECONDS after it was queued."""

    def __init__(self, urls: dict, forge_dir: str, http, log, clock=time.monotonic, sleep=time.sleep,
                 delay: float = DELAY_SECONDS, work: dict | None = None):
        self.urls, self.forge_dir, self.http, self.log = dict(urls), forge_dir, http, log
        self.clock, self.sleep, self.delay = clock, sleep, delay
        # business -> the repositories whose working copies follow, or None for all of them; absent: none.
        self.work = dict(work or {})
        # (when due, business, repository, which look: 0 is the mirror's sync), the next one due first.
        self.queue: queue.PriorityQueue = queue.PriorityQueue(MAX_QUEUED)
        self.pending: set = set()
        self.lock = threading.Lock()
        self.thread = None

    def sync(self, business: str, repo: str) -> bool:
        """Queue one; False when the business has no forge, it is queued
        already, or the queue is full (the forge's own interval catches up)."""
        if business not in self.urls:
            return False
        with self.lock:
            if (business, repo) in self.pending:
                return False
            try:
                self.queue.put_nowait((self.clock() + self.delay, business, repo, 0))
            except queue.Full:
                return False
            self.pending.add((business, repo))
            if self.thread is None:
                self.thread = threading.Thread(target=self.run, name="forge-sync", daemon=True)
                self.thread.start()
        return True

    def send(self, business: str, repo: str) -> str:
        """One sync; its outcome in fixed words."""
        with self.lock:
            self.pending.discard((business, repo))
        status, _ = self.ask(business, "POST", f"{repo}/mirror-sync")
        return "asked" if status == 200 else self.word(status)

    @staticmethod
    def word(status: int) -> str:
        return {0: "no_account", -1: "away", 401: "refused", 403: "refused", 404: "no_copy"}.get(status, "status")

    def ask(self, business: str, method: str, path: str) -> tuple:
        """(status, answer) of one call on /repos/; 0 without the account, -1 when the forge is away."""
        found = account(self.forge_dir, business)
        if found is None:
            return 0, b""
        auth = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            return self.http(method, f"{self.urls[business]}/api/v1/repos/{path}", headers, b"" if method == "POST" else None, TIMEOUT_SECONDS)
        except OSError:
            return -1, b""

    def works(self, business: str, repo: str) -> bool:
        return business in self.work and (self.work[business] is None or repo.lower() in self.work[business])

    def follow(self, business: str, repo: str) -> str:
        """The working copy's default branch brought up to the mirror's:
        `level` (nothing to bring yet), `followed`, `apart` (it has commits
        the mirror has not), or why not. Never by the answer's
        `commits_behind`: Forgejo 15 says 0 of a copy with a commit of its
        own, however far the mirror has gone (tried on 15.0.13, 2026-12-17)."""
        owner, _, name = repo.partition("/")
        path = f"{owner}{WORK_SUFFIX}/{name}/sync_fork"
        status, raw = self.ask(business, "GET", path)
        if status != 200:
            return self.word(status)
        try:
            found = json.loads(raw[:MAX_ANSWER])
            ours, theirs, allowed = found["fork_commit"], found["base_commit"], found["allowed"] is True
        except (ValueError, KeyError, TypeError):
            return "status"
        if not ours or not theirs:
            return "status"
        if ours == theirs:
            return "level"
        if not allowed:
            return "apart"
        status, _ = self.ask(business, "POST", path)
        return "followed" if status == 204 else self.word(status)

    def step(self) -> tuple:
        """Wait for the next thing queued to be due, then do it."""
        due, business, repo, look = self.queue.get()
        left = due - self.clock()
        if left > 0:
            self.sleep(left)
        result = self.follow(business, repo) if look else self.send(business, repo)
        if result == "apart" and look == len(FOLLOW_SECONDS):
            result = "diverged"
        if result in ("asked", "level", "apart") and look < len(FOLLOW_SECONDS) and self.works(business, repo):
            try:
                self.queue.put_nowait((self.clock() + FOLLOW_SECONDS[look] - (FOLLOW_SECONDS[look - 1] if look else 0), business, repo, look + 1))
            except queue.Full:
                pass                        # the mirrors Job brings it along
        return business, repo, result

    def run(self) -> None:
        while True:
            business, repo, result = self.step()
            if result not in ("asked", "level", "apart", "followed"):
                self.log(event="forge_sync", result=result, business=business, repo=repo)
