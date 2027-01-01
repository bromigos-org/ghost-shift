"""A moved repository's job log (its `home` is the lab forge), through the
account broker (POST /v1/forge/log; broker/forgelogs.py; docs/security.md,
"A moved repository's job logs").

    tail(owner, repo, task_id, max_bytes, token) -> str
    answer(owner, repo, task_id, max_bytes, token) -> dict

`task_id` is the forge's task id (its /actions/tasks `id`, which the forge
client gives a job in `run_jobs` and `check_runs`). The text is the END of
the log, at most `max_bytes` (4 MiB at most), each line as Forgejo keeps it:
a timestamp and a space first, `::error::` lines raw, and the step's own
command as a `⭐ Run Main …` line. Untrusted, as GitHub's logs are.

`tail` returns the text, as github.py's `job_log_tail`, and raises
GitHubError for anything else: `not_finished`, `no_log`, `empty`,
`unknown_layout` (409), `not_allowed` (403), `not_moved`/`home_unknown`
(409), `no_task`/`too_much` (422, not asked), and anything the broker or the
reader could not answer (503 after this client's tries). Never OSError, and
never "" for a log that could not be read.

`answer` asks the same and returns {"state": "log", "cut", "size", "text"}
or {"state": "empty" | "no_log" | "not_finished"}; it raises GitHubError
only for refusals and failures. `cut`: the log is longer than asked and its
start is missing; a caller must not read a line's absence from a cut log as
its absence from the job.

Standard library only.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.request

from . import brokerclient
from .github import GitHubError

__all__ = ["ROUTE", "MAX_BYTES", "tail", "answer"]

ROUTE = "/v1/forge/log"
MAX_BYTES = 4 * 1024 * 1024
# The broker answers JSON with escapes: 4 MiB of text can be seven times that.
MAX_ANSWER_BYTES = MAX_BYTES * 7 + 65536
TIMEOUT_SECONDS = 60


def _raw_size(text: str) -> float:
    """At least how many bytes of the log the text holds: its UTF-8 size, each U+FFFD
    (three bytes, for one bad byte read) counted as one; infinite for one that isn't text."""
    try:
        return len(text.encode("utf-8")) - 2 * text.count("\ufffd")
    except UnicodeEncodeError:
        return float("inf")


def answer(owner: str, repo: str, task_id: int, max_bytes: int, token, environ=None, ask=brokerclient.answer, sleep=time.sleep) -> dict:
    """`token`: the caller's own way to this job's identity token for the broker
    (a script passes brokerclient's; the library asks for none)."""
    environ = os.environ if environ is None else environ
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id < 1:
        raise GitHubError(422, "POST", ROUTE, "no_task")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 0 < max_bytes <= MAX_BYTES:
        raise GitHubError(422, "POST", ROUTE, "too_much")
    if owner.lower() != str(environ.get("GITHUB_REPOSITORY_OWNER", "")).lower():
        raise GitHubError(403, "POST", ROUTE, "not_allowed")
    broker = str(environ.get("AGENT_BROKER_URL", "")).rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise GitHubError(0, "POST", ROUTE, "AGENT_BROKER_URL is not an address like http://host:port")
    body = json.dumps({"repo": repo, "task": task_id, "bytes": max_bytes}, separators=(",", ":")).encode()
    status, why = 0, "no answer"
    for wait in [0, *brokerclient.waits(brokerclient.SHORT_PATIENCE)]:
        if wait:
            sleep(wait)
        try:
            bearer = token(broker)
        except Exception as error:  # noqa: BLE001 - whatever the caller's token way raised: GitHub's error, never another

            raise GitHubError(0, "POST", ROUTE, str(error) or type(error).__name__) from None
        request = urllib.request.Request(f"{broker}{ROUTE}", data=body, method="POST",
                                         headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json",
                                                  "Accept": "application/json", "User-Agent": "agent-forge-log"})
        try:
            status, found = ask(request, max_bytes=MAX_ANSWER_BYTES, timeout=TIMEOUT_SECONDS)
        except (OSError, http.client.HTTPException) as error:     # IncompleteRead among them
            status, why = 0, type(error).__name__
            continue
        if status == 200 and found.get("state") in ("log", "empty", "no_log", "not_finished"):
            if found["state"] == "log" and not (isinstance(found.get("text"), str) and found["text"] and isinstance(found.get("cut"), bool)
                                                and isinstance(found.get("size"), int) and not isinstance(found.get("size"), bool) and found["size"] > 0
                                                and _raw_size(found["text"]) <= max_bytes):
                raise GitHubError(502, "POST", ROUTE, "the broker's answer is not a log")
            return found
        why = str(found.get("error") or "no answer")[:60]
        if status not in brokerclient.PASSING_STATUSES:
            break
    raise GitHubError(status or 503, "POST", f"{ROUTE} {owner}/{repo} task {task_id}", why)


def tail(owner: str, repo: str, task_id: int, max_bytes: int, token, **kwargs) -> str:
    found = answer(owner, repo, task_id, max_bytes, token, **kwargs)
    if found["state"] != "log":
        raise GitHubError(409, "POST", f"{ROUTE} {owner}/{repo} task {task_id}", found["state"])
    return found["text"]
