"""The git mirror's wake (docs/events.md, "The git mirror"; lab-infra
docs/git-mirror.md; architecture "Less GitHub, fewer waits", phase 6).

A business whose events entry names `mirror` (its lab mirror's wake port,
http://git-mirror.git-mirror-<business>.svc.cluster.local:8081) has the
repository of every GitHub event that can mean new commits (a push, a pull
request's change, a check suite, a release, a branch or tag made or
deleted) fetched there at once: POST /v1/fetch {"repo": "<owner>/<name>"}.

Never on the event's path: a wake is queued, one thread per broker sends
them, a repository already queued is not queued twice, and a mirror that is
away costs one log line, never a retry (its own 15-minute sweep catches up).
Nothing is sent but the repository's name; no token goes there.

Standard library only.
"""

from __future__ import annotations

import json
import queue
import re
import threading

__all__ = ["MirrorWaker", "repo_of", "wanted", "url_ok", "TYPES"]

# GitHub event types after which a repository may hold commits the mirror
# lacks: the type, or its prefix before the action.
TYPES = ("push", "pull_request", "check_suite", "release", "create", "delete")
_REPO_RE = re.compile(r"([A-Za-z0-9_][A-Za-z0-9_.-]{0,99})/([A-Za-z0-9_][A-Za-z0-9_.-]{0,99})")
MAX_QUEUED = 500
TIMEOUT_SECONDS = 5


def url_ok(business: str, url) -> bool:
    """The business's own mirror's wake port, in the cluster, and nothing else."""
    return isinstance(url, str) and re.fullmatch(
        rf"http://git-mirror\.git-mirror-{re.escape(business)}\.svc(\.cluster\.local)?:8081", url) is not None


def repo_of(subject) -> str | None:
    """`owner/name` of an event's subject (`owner/name`, `owner/name#12`,
    `owner/name@abc1234`), else None."""
    if not isinstance(subject, str):
        return None
    match = _REPO_RE.match(subject)
    if not match or match.end() != len(subject) and subject[match.end()] not in "#@":
        return None
    name = match.group(0)
    return None if ".." in name or name.endswith(".git") else name


def wanted(kind: str) -> bool:
    return isinstance(kind, str) and kind.split(".", 1)[0] in TYPES


class MirrorWaker:
    """Sends the wakes, one at a time, from its own thread."""

    def __init__(self, urls: dict, http, log):
        self.urls, self.http, self.log = dict(urls), http, log
        self.queue: queue.Queue = queue.Queue(MAX_QUEUED)
        self.pending: set = set()
        self.lock = threading.Lock()
        self.thread = None

    def wake(self, business: str, repo: str) -> bool:
        """Queue one; False when the business has no mirror, it is queued
        already, or the queue is full (the sweep catches up)."""
        if business not in self.urls:
            return False
        with self.lock:
            if (business, repo) in self.pending:
                return False
            try:
                self.queue.put_nowait((business, repo))
            except queue.Full:
                return False
            self.pending.add((business, repo))
            if self.thread is None:
                self.thread = threading.Thread(target=self.run, name="mirror-wake", daemon=True)
                self.thread.start()
        return True

    def send(self, business: str, repo: str) -> str:
        """One wake; its outcome in fixed words."""
        with self.lock:
            self.pending.discard((business, repo))
        body = json.dumps({"repo": repo}).encode()
        try:
            status, _ = self.http("POST", f"{self.urls[business]}/v1/fetch", {"Content-Type": "application/json", "User-Agent": "agent-broker"},
                                  body, TIMEOUT_SECONDS)
        except OSError:
            return "away"
        return "queued" if status == 202 else "refused" if status in (400, 404) else "status"

    def run(self) -> None:
        while True:
            business, repo = self.queue.get()
            result = self.send(business, repo)
            if result != "queued":
                self.log(event="mirror_wake", result=result, business=business, repo=repo)
