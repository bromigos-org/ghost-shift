"""Starts a workflow on a business's lab forge, as the forge's engine account
(docs/events.md, "Runs the engine starts on the forge").

The one function that does it: whoever needs a run there adds a kind to
STARTS and calls it. What a kind may start is fixed here, in code: one
workflow file, always the default branch's copy (`ref`), and inputs by exact
name, each held to a pattern. The setting names only the repositories, kind by
kind (`forge_starts` of the business's events entry), so allowing one kind
never allows another.

  * Every job of a repository can read every run's inputs. So an input is a
    number or an id, never a ticket's words or anything secret, and a pattern
    allows nothing free-form.
  * The run's actor is what tells its starter's work from a run a job started
    itself: on Forgejo any job can dispatch its repository's workflows with
    its own token, and that run differs in its actor alone (`forgejo-actions`).
    Who trusts such a run (the previews server, an identity check here) wants
    ENGINE. So the call is made as ENGINE or not at all, and never for a ghost
    (`Sudo`).

`site-preview` (lab-infra docs/previews.md): a pull request opened or pushed to
on a listed repository of the forge starts main's `site-preview.yml` with its
number. forgehooks.py calls `later` for the forge's own signed webhook, once
the store has taken the event as new. The workflow reads the pull request's commit from the forge itself.

`media` (docs/media-keeper.md, "Re-shoots in CI"): the pictures the media
doctor found out of date, by their ids, made again in the repository's own CI.

`desk-prepare` and `desk-finish` (docs/desk-always-on.md, "On the lab's forge"):
a call's page and memory before VECTOR's desk takes it, and what the call left.

`chain:<file>` (docs/security.md, "A run as a chain of runs"): one step of a
ghost's run. runchain.py starts it with `start` alone, looks a lost answer up
at the forge, and never uses `later`.

Never on the webhook's path: a start is queued, and one thread sends them. The
forge doesn't send a webhook again, so a start it didn't answer, or answered
with a server error, is tried again twice. One it took and whose answer was
lost then runs again, three times at most: what a kind starts must stand that (the preview's later run replaces the earlier). Every
start is one log line. Standard library only.
"""

from __future__ import annotations

import base64
import contextlib
import heapq
import http.client
import json
import re
import threading
import time
from typing import NamedTuple

import forgewake  # beside this file

__all__ = ["ENGINE", "STARTS", "ForgeStarter", "Start", "pull_of"]

ENGINE = "forge-engine"
RETRY_SECONDS = (15, 90)
TIMEOUT_SECONDS = 10
MAX_ANSWER = 64 * 1024
MAX_QUEUED = 200


class Start(NamedTuple):
    workflow: str
    inputs: dict        # name -> the pattern its whole value has; every one is sent, and no other
    ref: str = "main"


_ASSET = r"[a-z0-9][a-z0-9._-]{0,59}"
_CHAIN = {"start": r"st-[0-9a-f]{32}", "step": r"[a-z][a-z-]{0,30}", "try": r"[1-3]"}
STARTS = {
    "media": Start("media-reshoot.yml", {"only": rf"{_ASSET}(?:,{_ASSET}){{0,199}}"}),       # ids of the repository's media.toml, never a glob
    "site-preview": Start("site-preview.yml", {"pr": r"[1-9][0-9]{0,6}"}),
    # The always-on desk's two runs (deskstarter.py): both or neither. All they are told is the broker's own id; the rest they ask it for.
    "desk-prepare": Start("desk-prepare.yml", {"offer": r"ds[rj]_[0-9a-f]{24}"}),
    "desk-finish": Start("desk-finish.yml", {"finished": r"dsf_[0-9a-f]{24}"}),
    # The steps of a ghost's run as a chain of runs (runchain.py CHAINS), a kind a file. Which repositories, that module's own setting says.
    **{f"chain:{file}": Start(file, _CHAIN) for file in (
        "schedule-report.yml", "scan.yml", "schedule-scanned.yml",
        "work.yml", "work-lab.yml", "work-verify.yml", "tests.yml", "work-judge.yml", "gate.yml", "work-decide.yml", "second-review.yml", "work-finish.yml",
        "work-arm64.yml", "tests-arm64.yml", "gate-arm64.yml", "second-review-arm64.yml",
        "schedule.yml", "schedule-file.yml", "review.yml", "review-decide.yml", "review-report.yml")},
}


def pull_of(event_type: str, data: dict) -> tuple | None:
    """(repository, number) of an open pull request the signed webhook says
    was opened, opened again or pushed to; None for anything else."""
    action, pull, repository = data.get("action"), data.get("pull_request"), data.get("repository")
    if (event_type, action) not in (("pull_request", "opened"), ("pull_request", "reopened"), ("pull_request_sync", "synchronized")):
        return None
    if not isinstance(pull, dict) or not isinstance(repository, dict) or pull.get("state") != "open":
        return None
    name, number = repository.get("full_name"), pull.get("number")
    if not isinstance(name, str) or isinstance(number, bool) or not isinstance(number, int):
        return None
    return name, number


class ForgeStarter:
    """`urls`: business -> its forge's API. `allowed`: business -> kind -> the
    repositories, lower case, whose workflow of that kind it may start."""

    def __init__(self, urls: dict, forge_dir: str, allowed: dict, http, log, clock=time.monotonic):
        self.urls, self.forge_dir, self.http, self.log, self.clock = dict(urls), forge_dir, http, log, clock
        self.allowed = {b: {kind: frozenset(r.lower() for r in repos) for kind, repos in kinds.items()} for b, kinds in allowed.items()}
        # A heap of (when due, a count that keeps the order, business, kind, repository, inputs, which try).
        self.jobs: list = []
        self.count = 0
        self.changed = threading.Condition()
        self.thread = None

    def may(self, business: str, kind: str, repo: str) -> bool:
        return (business in self.urls and kind in STARTS and isinstance(repo, str)
                and repo.lower() in self.allowed.get(business, {}).get(kind, ()))

    @staticmethod
    def checked(kind: str, inputs) -> dict | None:
        """A copy of the inputs, each by its exact name and pattern, or None."""
        wanted = STARTS[kind].inputs
        found = dict(inputs) if isinstance(inputs, dict) else {}
        good = set(found) == set(wanted) and all(isinstance(v, str) and re.fullmatch(wanted[k], v, re.ASCII) for k, v in found.items())
        return found if good else None

    def start(self, business: str, kind: str, repo: str, inputs: dict) -> tuple:
        """(what happened, the run's id or 0), at once: `started`, or why not:
        `not_allowed`, `bad_inputs`, `no_account`, `wrong_account`, `away`,
        `refused`, `no_workflow` or `status`."""
        if not self.may(business, kind, repo):
            return "not_allowed", 0
        what, sent = STARTS[kind], self.checked(kind, inputs)
        if sent is None:
            return "bad_inputs", 0
        found = forgewake.account(self.forge_dir, business)
        if found is None:
            return "no_account", 0
        if found[0] != ENGINE:
            return "wrong_account", 0
        auth = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "agent-broker"}
        body = json.dumps({"ref": what.ref, "inputs": sent, "return_run_info": True}, separators=(",", ":")).encode()
        try:
            status, raw = self.http("POST", f"{self.urls[business]}/api/v1/repos/{repo}/actions/workflows/{what.workflow}/dispatches",
                                    headers, body, TIMEOUT_SECONDS)
        except (OSError, http.client.HTTPException):     # the second: an answer that broke off
            return "away", 0
        if status not in (201, 204):
            return {401: "refused", 403: "refused", 404: "no_workflow"}.get(status, "away" if status >= 500 else "status"), 0
        try:
            run = json.loads(raw[:MAX_ANSWER])["id"]
        except (ValueError, KeyError, TypeError):
            run = 0
        return "started", run if isinstance(run, int) and not isinstance(run, bool) and run > 0 else 0

    def later(self, business: str, kind: str, repo: str, inputs: dict) -> str:
        """Queue one: `queued`, or why not: `not_allowed`, `bad_inputs`, `full`."""
        if not self.may(business, kind, repo):
            return "not_allowed"
        sent = self.checked(kind, inputs)
        if sent is None:
            return "bad_inputs"
        return "queued" if self._put(0, business, kind, repo, sent, 0) else "full"

    def _put(self, wait: float, *job) -> bool:
        with self.changed:
            if len(self.jobs) >= MAX_QUEUED:
                return False
            self.count += 1
            heapq.heappush(self.jobs, (self.clock() + wait, self.count, *job))
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.run, name="forge-start", daemon=True)
                self.thread.start()
            self.changed.notify()
        return True

    def due(self) -> tuple:
        """(the next one that is due, None), or (None, how long until one may be; None: nothing waits)."""
        with self.changed:
            if not self.jobs:
                return None, None
            left = self.jobs[0][0] - self.clock()
            return (None, left) if left > 0 else (heapq.heappop(self.jobs), None)

    def do(self, job: tuple) -> None:
        _due, _count, business, kind, repo, inputs, tries = job
        result, run = self.start(business, kind, repo, inputs)
        again = result == "away" and tries < len(RETRY_SECONDS) and self._put(RETRY_SECONDS[tries], business, kind, repo, inputs, tries + 1)
        self.log(event="forge_start", result=result, business=business, kind=kind, repo=repo, inputs=inputs, run=run or None, again=again or None)

    def run(self) -> None:
        while True:
            with self.changed:      # looked at and waited for under one lock, so no notify falls between
                job, left = self.due()
                while job is None:
                    self.changed.wait(left)
                    job, left = self.due()
            try:
                self.do(job)
            except Exception as error:  # noqa: BLE001 - one bad start never ends the thread
                with contextlib.suppress(Exception):    # it may be the log itself that failed
                    self.log(event="forge_start", result="failed", reason=type(error).__name__)
