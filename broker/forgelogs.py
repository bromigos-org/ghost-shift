"""A job's log on the lab forge, for our own jobs, through the broker
(docs/security.md, "A moved repository's job logs"; POST /v1/forge/log).

Forgejo has no API for a job's log, and its web route ignores tokens. The
forge's own reader (lab-infra helm/forgejo `logReader`, files/log_reader.py)
mounts its `actions_log` folder read-only and answers the broker alone, by
network policy and its token (`<BROKER_FORGE_DIR>/<business>/log_token`).
This asks it, after:

  * the run proves itself (`Broker.prove_run`, route `forge_log`), and its
    token is spent once; only the workflows in LOG_READERS ask;
  * the repository's home is `forge` by the broker's own word (homes.py), and
    it is the run's own organisation's;
  * a run on a public repository asks only about public ones;
  * the forge's own task list says the task is finished. A running or waiting
    one is `not_finished`: Forgejo writes the file only when it ends. The
    repository's list is read first; only a task it doesn't list is looked for
    in its working copy (`<owner>-work/<name>`, where a change is tested), with
    the same checks: that copy's visibility, and a pass's scope by the
    repository's name and the run's own pull requests' heads.

The answer is untrusted text, as GitHub's logs are: {"state": "log", "cut",
"size", "text"} (the end of the log, at most `bytes`; `cut` when its start
is missing), or {"state": "empty" | "no_log" | "not_finished"}. A layout the
reader does not know is a refusal (`unknown_layout`), never an empty log.

Standard library only.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

import forgetokens  # beside this file: a repository's working copy on the forge

__all__ = ["LOG_ROUTE", "MAX_LOG_BODY", "MAX_LOG_BYTES", "LOG_READERS", "READER_PORT", "read_log", "ForgeLogs", "REFUSALS"]

LOG_ROUTE = "/v1/forge/log"
MAX_LOG_BODY = 1024
MAX_LOG_BYTES = 4 * 1024 * 1024
# The workflows whose jobs read a failed job's log: the tick's planner, a work
# run (the checks a fix must make pass), and the schedules (the shift doctor).
LOG_READERS = frozenset({"tick.yml", "work.yml", "schedule.yml"})
READER_PORT = 8093
TIMEOUT_SECONDS = 30
MAX_TASK_PAGES, TASK_PAGE = 20, 50
# Forgejo's task states while it has no file yet, and those of a task that ended;
# any other is not read (`task_state`).
UNFINISHED = frozenset({"running", "waiting", "blocked"})
ENDED = frozenset({"success", "failure", "cancelled", "skipped"})
REFUSALS = frozenset({"not_allowed", "unknown_layout", "off", "unknown_task", "task_state", "out_of_scope"})
_REPO_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]{32,128}")


def read_log(body: bytes) -> dict | None:
    """The ask, held to its shape: {"repo", "task", "bytes"}."""
    try:
        data = json.loads(body) if len(body) <= MAX_LOG_BODY else None
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or set(data) != {"repo", "task", "bytes"}:
        return None
    if not isinstance(data["repo"], str) or not _REPO_RE.fullmatch(data["repo"]) or data["repo"].endswith(".git"):
        return None
    for name, most in (("task", 2 ** 62), ("bytes", MAX_LOG_BYTES)):
        value = data[name]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= most:
            return None
    return data


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _post(url: str, token: str, body: bytes, timeout: float) -> tuple:
    """(status, JSON object or None) from the reader; raises OSError when it did not answer.
    No proxy and no redirect: the token goes to the reader and nowhere else."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "agent-broker"})
    try:
        try:
            with opener.open(request, timeout=timeout) as response:
                status, raw = response.status, response.read(MAX_LOG_BYTES * 7 + 65536)
        except urllib.error.HTTPError as error:
            with error:
                status, raw = error.code, error.read(65536)
    except (urllib.error.URLError, ValueError, TimeoutError, http.client.HTTPException) as error:
        raise OSError(type(error).__name__) from None
    try:
        data = json.loads(raw)
    except ValueError:
        return status, None
    return status, data if isinstance(data, dict) else None


def _raw_size(text: str) -> float:
    """At least how many bytes of the log the text holds: its UTF-8 size, each U+FFFD
    (three bytes, for one bad byte read) counted as one; infinite for one that isn't
    text (a lone surrogate)."""
    try:
        return len(text.encode("utf-8")) - 2 * text.count("\ufffd")
    except UnicodeEncodeError:
        return float("inf")


class ForgeLogs:
    """The reader of each business's forge (`forge`: forgetokens.ForgeTokens,
    whose engine account reads the forge's task list and visibility)."""

    def __init__(self, forge, forge_dir: str, post=_post):
        self.forge, self.forge_dir, self.post = forge, forge_dir, post
        # The forge lane's candidates through the store (`(method, path, business, body) -> (status, answer)`), set by main().
        self.candidates = None
        # Refusals by a pass's scope since this start: /healthz says them, the shift doctor reads them.
        self.refused: dict = {}

    def _reader(self, business: str) -> str:
        """The reader's address, beside the forge's own (forgejo-http -> forgejo-logs)."""
        found = re.fullmatch(r"http://forgejo-http\.(forgejo-[a-z0-9-]+)\.svc\.cluster\.local:[0-9]+", str(self.forge.urls.get(business) or ""))
        return f"http://forgejo-logs.{found.group(1)}.svc.cluster.local:{READER_PORT}/v1/tail" if found else ""

    def _token(self, business: str) -> str:
        try:
            with open(os.path.join(self.forge_dir, business, "log_token"), "rb") as handle:
                value = handle.read(256).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return ""
        return value if _TOKEN_RE.fullmatch(value) else ""

    def _read(self, business: str, path: str):
        status, raw = self.forge._send(business, "GET", path, timeout=TIMEOUT_SECONDS)
        if status != 200:
            return None, self.forge._why(status)
        try:
            return json.loads(raw), ""
        except ValueError:
            return None, "forge_answer"

    def private(self, business: str, repository: str):
        """Whether a repository on the forge is private: True, False, or None (unknown)."""
        found, _ = self._read(business, f"/repos/{repository}")
        value = found.get("private") if isinstance(found, dict) else None
        return value if isinstance(value, bool) else None

    def _task(self, business: str, repository: str, task: int):
        """The forge's task `task` of the repository ({id, status, ...}), None when not listed, or why not."""
        for page in range(1, MAX_TASK_PAGES + 1):
            listed, why = self._read(business, f"/repos/{repository}/actions/tasks?{urllib.parse.urlencode({'limit': TASK_PAGE, 'page': page})}")
            if why:
                return None, why
            runs = listed.get("workflow_runs") if isinstance(listed, dict) else None
            if not isinstance(runs, list):
                return None, "forge_answer"
            for item in runs:
                if isinstance(item, dict) and item.get("id") == task:
                    return item, ""
            if len(runs) < TASK_PAGE:
                return None, ""
        return None, ""

    # -- a pass's scope (aaf43e20's pass kinds): which logs a job that holds one may read
    def _run_pulls(self, business: str, repository: str, scope, cost: dict | None = None) -> tuple:
        """The run's own pull requests, open or closed (the lane closes one red twice): their
        numbers, and every head each had (the forge's own list of its commits), so a fix run
        still reads the log of the head it is fixing after it pushed a new one. A review run's
        is read by its number, one call; a work run's by its branch, from the repository's list
        (the forge's list of pull requests takes no head branch): up to MAX_TASK_PAGES calls,
        counted in `cost` (`pull_reads`) for the broker's log."""
        cost = {} if cost is None else cost
        cost["pull_reads"] = 0
        if getattr(scope, "issue", None):
            branches = {f"agent/issue-{int(scope.issue)}"}
        elif str(getattr(scope, "subject", "") or "").startswith("plane:"):
            branches = {f"agent/{str(scope.subject).split(':', 1)[1]}"}
        else:
            branches = set()
        numbers, heads = set(), set()
        for page in range(1, MAX_TASK_PAGES + 1):
            if not branches and getattr(scope, "pull", None):
                one, why = self._read(business, f"/repos/{repository}/pulls/{int(scope.pull)}")
                cost["pull_reads"] += 1
                listed = [one] if not why and isinstance(one, dict) else None
            else:
                listed, why = self._read(business, f"/repos/{repository}/pulls?{urllib.parse.urlencode({'state': 'all', 'limit': TASK_PAGE, 'page': page})}")
                cost["pull_reads"] += 1
            if why or not isinstance(listed, list):
                break
            for pull in listed:
                if not isinstance(pull, dict) or not isinstance(pull.get("number"), int):
                    continue
                head = pull.get("head") or {}
                where = str((head.get("repo") or {}).get("full_name") or "").lower()
                ours = {repository.lower(), f"{repository.split('/', 1)[0]}-work/{repository.split('/', 1)[-1]}".lower()}
                # A work run's: by its head branch in the repository it pushes to (its number alone proves
                # nothing, nor a same-named branch of another fork); a review run's: its number.
                if (not branches and getattr(scope, "pull", None) and pull["number"] == scope.pull) or (str(head.get("ref") or "") in branches and where in ours):
                    numbers.add(pull["number"])
                    if isinstance(head.get("sha"), str):
                        heads.add(head["sha"])
            if len(listed) < TASK_PAGE:
                break
        for number in sorted(numbers):
            cost["pull_reads"] += 1
            commits, why = self._read(business, f"/repos/{repository}/pulls/{number}/commits?limit={TASK_PAGE}")
            for commit in commits if isinstance(commits, list) else []:
                if isinstance(commit, dict) and isinstance(commit.get("sha"), str):
                    heads.add(commit["sha"])
        return numbers, heads

    def _candidate_holds(self, business: str, repository: str, sha: str, numbers: set) -> bool:
        """The task's commit is one of the forge lane's candidates (its own record through the
        store, a9329bf8's `candidates`), and that candidate held one of the run's pull requests
        (by number: the head it was tested at may be older than the run's head now)."""
        if self.candidates is None or not numbers:
            return False
        try:
            status, said = self.candidates("POST", "/v1/forge/candidates", business, {"schema": 1, "repo": repository, "sha": sha})
        except Exception:  # noqa: BLE001 - no answer: not held
            return False
        if status != 200 or not isinstance(said, dict) or said.get("found") is not True:
            return False
        return any(isinstance(h, dict) and h.get("number") in numbers for h in said.get("holds") or [])

    def _in_scope(self, business: str, repository: str, found: dict, scope, cost: dict | None = None) -> bool:
        if not scope.has(repository.rsplit("/", 1)[-1]):
            return False
        if not (getattr(scope, "issue", None) or getattr(scope, "pull", None) or getattr(scope, "subject", None)):
            return True                     # a schedule's pass: its repositories
        numbers, heads = self._run_pulls(business, repository, scope, cost)
        sha = str(found.get("head_sha") or "")
        return bool(sha) and (sha in heads or self._candidate_holds(business, repository, sha, numbers))

    def tail(self, business: str, repository: str, task: int, most: int, caller_public: bool, scope=None, cost: dict | None = None) -> tuple:
        """(the answer or None, why). `repository` is `<owner>/<name>` as the forge names it.
        `scope`: a pass's (None for an identity token): only the run's own logs, or its
        repositories' for a schedule. `cost`, if given, is told how many forge calls finding
        the run's own pull requests took (`pull_reads`), for the broker's log."""
        if not self.forge.on(business):
            return None, "off"
        private = self.private(business, repository)
        if private is None:
            return None, "forge_unknown"
        if private and caller_public:
            return None, "not_allowed"       # a public repository's run reads public logs only
        found, why = self._task(business, repository, task)
        if why:
            return None, why
        where = repository
        if found is None:
            # A change of the engine's or a builder's is tested in the repository's working copy (`<owner>-work/<name>`,
            # forgetokens.work_repository): looked for there only when the repository itself doesn't list it, so a
            # repository's own task is always its own. The same checks below, the scope's by the repository's name.
            work = forgetokens.work_repository(repository)
            work_private = self.private(business, work) if work else None
            if work_private is None:
                return None, "unknown_task"
            if work_private and caller_public:
                return None, "not_allowed"
            found, why = self._task(business, work, task)
            if why:
                return None, why
            where = work
        if found is None:
            # Not one of this repository's tasks the forge lists, nor its working copy's: never asked of the reader.
            return None, "unknown_task"
        if scope is not None and not self._in_scope(business, repository, found, scope, cost):
            self.refused["out_of_scope"] = self.refused.get("out_of_scope", 0) + 1
            return None, "out_of_scope"
        status = str(found.get("status") or "")
        if status in UNFINISHED:
            return {"state": "not_finished"}, "not_finished"
        if status not in ENDED:
            return None, "task_state"       # a state this does not know: never read as ended
        url, token = self._reader(business), self._token(business)
        if not url or not token:
            return None, "off"
        body = json.dumps({"repo": where, "task": task, "bytes": most}, separators=(",", ":")).encode()
        try:
            status, said = self.post(url, token, body, TIMEOUT_SECONDS)
        except OSError:
            return None, "reader_away"
        if status == 500 and isinstance(said, dict) and said.get("error") == "unknown_layout":
            return None, "unknown_layout"
        if status != 200 or not isinstance(said, dict):
            return None, f"reader_{status}"
        state = said.get("state")
        size = said.get("size")
        if (state == "log" and isinstance(said.get("text"), str) and said["text"] and isinstance(said.get("cut"), bool)
                and isinstance(size, int) and not isinstance(size, bool) and size > 0
                # At most what was asked: as UTF-8, each U+FFFD counted as the one bad byte it replaced.
                and _raw_size(said["text"]) <= most):
            return {"state": "log", "cut": said["cut"], "size": said["size"], "text": said["text"]}, "log"
        if state in ("empty", "no_log"):
            return {"state": state}, state
        return None, "reader_answer"
