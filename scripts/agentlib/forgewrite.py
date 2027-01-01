"""Writes to a moved repository's tickets (its `home` is the lab forge),
with the same names and answers as agentlib/github.py's, through the
account broker (POST /v1/forge/issue; broker/forgewrites.py; docs/security.md,
"A moved repository's tickets").

No run holds a forge token: each write is asked of the broker with a fresh
identity token for this job, and the broker writes it as the engine's forge
account, or as the ghost a caller names (`speaker`). The answer is GitHub's
shape in the fields callers read; a refusal or no answer raises GitHubError
as GitHub's would, so callers need no second path.

Every write carries a key, and the broker finds an earlier write with the
same key before it writes, so asking again is safe: after a lost answer, a
broker restart or a re-run of this job. The key is this run's (the same
across its attempts) and the ask's, unless a caller gives its own (`key=`)
for a write that must stay one across runs.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
import urllib.request

from . import brokerclient
from .github import GitHubError

__all__ = ["ForgeWrite", "ROUTE", "ENGINE", "write_key"]

ROUTE = "/v1/forge/issue"
ENGINE = "engine"
# The accounts the engine and its ghosts write with there (broker/forgewrites.py), as agentlib/forgeread.py `_person` names one no person has.
# Nobody's name on GitHub has an `@` in it.
ENGINE_LOGIN = re.compile(r"(?:forge-engine|ghost-[a-z][a-z-]*)@forge")
NOT_PLANNED = "not planned"
# The broker answers JSON with ASCII escapes: 60,000 characters outside the BMP are 720 KB.
MAX_ANSWER_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 60


def write_key(run_id: str, action: str, repo: str, fields: dict) -> str:
    """The key of an ask: this run's and what it asks, so a re-run of the job
    asks with the same key and a different ask never shares one."""
    data = json.dumps({"run": str(run_id), "action": action, "repo": repo, "fields": fields}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class ForgeWrite:
    """The ticket writes of agentlib/github.py's `GitHub`, for repositories
    that have moved (callers choose it by `projects.home()`)."""

    def __init__(self, broker: str, token, speaker: str = ENGINE, environ=None, answer=brokerclient.answer, sleep=time.sleep):
        """`token`: the caller's own way to this job's identity token for the
        broker (a script passes brokerclient's; the library asks for none)."""
        self.broker, self.speaker = broker.rstrip("/"), speaker
        self.environ = os.environ if environ is None else environ
        self.answer, self.token, self.sleep = answer, token, sleep
        if not brokerclient.BROKER_URL_RE.fullmatch(self.broker):
            raise ValueError("AGENT_BROKER_URL is not an address like http://host:port")

    @classmethod
    def with_pass(cls, broker: str, variable: str = "FORGE_WRITE_PASS_FILE", **kwargs) -> "ForgeWrite":
        """For a job that holds no identity token (work.yml `finish`, review.yml `report`): it writes with
        the run's pass `forge`, from the file `variable` names (brokerclient.run_pass). No pass: every
        write raises GitHubError, said in the run's log; never an identity token instead."""
        def token(audience: str) -> str:
            found = brokerclient.run_pass(variable)
            if not found:
                raise brokerclient.NoToken(f"no pass `forge` in {variable}: this job writes nothing on the lab forge")
            return found
        return cls(broker, token, **kwargs)

    def _ask(self, owner: str, repo: str, action: str, fields: dict, key: str | None = None, speaker: str | None = None) -> dict:
        run = self.environ.get("GITHUB_RUN_ID", "")
        if not run.isdigit():
            raise GitHubError(0, "POST", ROUTE, "no run id: a moved repository's tickets are written by a workflow run only")
        # The broker writes to the run's own organisation's repository: another owner asked is refused here, never written there.
        if owner.lower() != str(self.environ.get("GITHUB_REPOSITORY_OWNER", "")).lower():
            raise GitHubError(403, "POST", ROUTE, f"{owner}/{repo} is not this run's organisation's: a moved repository's tickets are written for the run's own")
        speaker = speaker or self.speaker
        if key is None:
            # A comment or a ticket: the run's and the ask's, so a re-run finds the first on the forge.
            # Anything else: this ask's own (its retries share it), so asking the same thing again
            # later in the run, or in a re-run, is a new write decided anew.
            key = write_key(run, action, f"{owner}/{repo}", {**fields, "as": speaker}) if action in ("comment", "create") else secrets.token_hex(32)
        ask = {"repo": repo, "action": action, "key": key, "as": speaker, **fields}
        body = json.dumps(ask, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        status, why = 0, "no answer"
        for wait in [0, *brokerclient.waits(brokerclient.SHORT_PATIENCE)]:
            if wait:
                self.sleep(wait)
            try:
                token = self.token(self.broker)
            except brokerclient.NoToken as error:
                print(f"::warning::the lab forge was not asked to {action} on {owner}/{repo}: {error}", flush=True)
                raise GitHubError(0, "POST", ROUTE, str(error)) from None
            request = urllib.request.Request(f"{self.broker}{ROUTE}", data=body, method="POST",
                                             headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                                      "Accept": "application/json", "User-Agent": "agent-forge-write"})
            try:
                status, found = self.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=TIMEOUT_SECONDS)
            except OSError as error:
                status, why = 0, type(error).__name__
                continue
            if status == 200 and isinstance(found.get("answer"), dict):
                return found["answer"]
            why = str(found.get("error") or "no answer")[:60]
            if status not in brokerclient.PASSING_STATUSES:
                break
        # A refusal is one line in the run's log (a narrowing that refuses a path in use shows the first day).
        print(f"::warning::the lab forge refused {action} on {owner}/{repo}: {why} ({status})", flush=True)
        raise GitHubError(status, "POST", f"{ROUTE} {action} {owner}/{repo}", why)

    # -- github.py's names and arguments
    def comment(self, owner: str, repo: str, number: int, body: str, *, key: str | None = None, speaker: str | None = None) -> dict:
        return self._ask(owner, repo, "comment", {"issue": int(number), "text": body}, key, speaker)

    def update_comment(self, owner: str, repo: str, comment_id: int, body: str, *, key: str | None = None, speaker: str | None = None) -> dict:
        return self._ask(owner, repo, "edit_comment", {"comment": int(comment_id), "text": body}, key, speaker)

    def add_labels(self, owner: str, repo: str, number: int, labels: list[str], *, speaker: str | None = None):
        """GitHub makes a label it lacks; so does the broker (the forge would not)."""
        return self._ask(owner, repo, "add_labels", {"issue": int(number), "labels": list(dict.fromkeys(labels))}, None, speaker).get("labels", [])

    def remove_label(self, owner: str, repo: str, number: int, label: str, *, speaker: str | None = None) -> bool:
        return bool(self._ask(owner, repo, "remove_label", {"issue": int(number), "label": label}, None, speaker).get("removed"))

    def ensure_label(self, owner: str, repo: str, name: str, color: str, description: str):
        self._ask(owner, repo, "ensure_label", {"name": name, "color": color, "description": description or ""})

    def close_issue(self, owner: str, repo: str, number: int, reason: str = "completed", *, speaker: str | None = None) -> dict:
        """Close an issue, as `completed` or `not_planned` (the label NOT_PLANNED on the forge)."""
        return self._ask(owner, repo, "close", {"issue": int(number), "reason": reason}, None, speaker)

    def reopen_issue(self, owner: str, repo: str, number: int, *, speaker: str | None = None) -> dict:
        return self._ask(owner, repo, "reopen", {"issue": int(number)}, None, speaker)

    def create_issue(self, owner: str, repo: str, title: str, body: str, labels: list[str], assignees: list[str] | None = None,
                     milestone=None, *, key: str | None = None, speaker: str | None = None) -> dict:
        """`milestone`: the forge's open milestone, by its id (as the forge's
        read of open milestones gives it) or its title. `key`: the caller's own, for a ticket
        that is one per key across runs (a tracker item's): its text may differ when asked again;
        such a ticket is asked with no assignee and no milestone."""
        # A caller's own key is one ticket per key, whatever its text (broker/forgewrites.py `ask_key`):
        # found again after a lost answer even if the text changed since, and brought up to date.
        return self._ask(owner, repo, "create", {"title": title, "text": body, "labels": list(dict.fromkeys(labels)),
                                                  "assignees": list(dict.fromkeys(assignees or [])), "milestone": milestone or "",
                                                  **({"one": True} if key else {})}, key, speaker)

    def update_issue(self, owner: str, repo: str, number: int, body: str, *, was: str = "", key: str | None = None, speaker: str | None = None) -> dict:
        """Replace the text of a ticket the engine (or the ghost) wrote; never a person's. `was`: the SHA-256 of the text
        the new one was made from; the broker refuses when it is another by now. A scheduled job's filing step must say it."""
        return self._ask(owner, repo, "edit", {"issue": int(number), "text": body, **({"was": was} if was else {})}, key, speaker)

    def assign(self, owner: str, repo: str, number: int, logins: list[str], *, speaker: str | None = None) -> dict:
        return self._ask(owner, repo, "assign", {"issue": int(number), "assignees": list(dict.fromkeys(logins))}, None, speaker)
