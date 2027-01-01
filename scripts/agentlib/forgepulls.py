"""What the tick's Act asks about a pull request of a repository on the lab
forge: open one from the engine's working copy, close one the engine opened,
have an approved one landed, drop one of the engine's own branches, start a
pull request's checks again, or open one that changes a job or the goals. Through the account broker (`POST /v1/forge/pr`, broker/forgetokens.py), which takes
the tick's identity alone and holds each to its own rules.

`land` starts the merge lane and lands nothing by itself: the lane reads the
verdict of that very head again, tests it on the default branch and lands it.
So the answer to a caller is what was asked, never that it is merged.

Each may be asked twice: what is done already is said so. Standard library.
"""

from __future__ import annotations

import json
import time
import urllib.request

from . import brokerclient
from .github import GitHubError

__all__ = ["ForgePulls", "ASKED"]

ROUTE = "/v1/forge/pr"
ASKED = ("asked", "asked_already", "landed")        # `land`: the lane has it, or had it. Any other word: it was not asked, and why.
TIMEOUT_SECONDS, MAX_ANSWER_BYTES = 60, 64 * 1024
MAX_NOTE, MAX_COMMENT = 2000, 8000
# `again`'s refusals that stand, in words.
WARNED = {"closed_by_another": "it was closed by somebody else, or the engine wrote on it after closing it, so it stays closed until a person opens it", "timeline_full": "its timeline has no room for another close and reopen; a new push starts them"}


class ForgePulls:
    def __init__(self, broker: str, token, org: str, answer=brokerclient.answer, sleep=time.sleep):
        """`token(audience)`: the script's own way to this job's identity token for the broker, a new one each time."""
        self.broker, self.token, self.org, self.answer, self.sleep = broker.rstrip("/"), token, org, answer, sleep
        if not brokerclient.BROKER_URL_RE.fullmatch(self.broker):
            raise ValueError("AGENT_BROKER_URL is not an address like http://host:port")

    def _ask(self, owner: str, repo: str, action: str, **fields) -> dict:
        if str(owner).lower() != self.org.lower():
            raise GitHubError(403, "POST", ROUTE, f"{owner}/{repo} is not this business's")         # the broker takes no owner: it would be ours of that name
        body = json.dumps({"schema": 1, "action": action, "repo": repo, **fields}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        status, why = 0, "no answer"
        for wait in [0, *brokerclient.waits(brokerclient.SHORT_PATIENCE)]:
            if wait:
                self.sleep(wait)
            try:
                request = urllib.request.Request(f"{self.broker}{ROUTE}", data=body, method="POST", headers={
                    "Authorization": f"Bearer {self.token(self.broker)}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-forge-pulls"})
                status, found = self.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=TIMEOUT_SECONDS)
            except brokerclient.NoToken as error:
                status, why = 0, str(error)
                break
            except OSError as error:
                status, why = 0, type(error).__name__
                continue
            if status == 200 and isinstance(found, dict):
                return found
            why = str((found or {}).get("reason") or (found or {}).get("error") or "no answer")[:60]
            if status not in brokerclient.PASSING_STATUSES:
                break
        raise GitHubError(status, "POST", f"{ROUTE} {action} {owner}/{repo}", why)

    def open_pull(self, owner: str, repo: str, branch: str, base: str, title: str, text: str, key: str, draft: bool = False) -> dict:
        """{"number", "created", "state"}; one pull request for one `key`, whatever became of it."""
        found = self._ask(owner, repo, "open", head=branch, base=base, title=title, text=text, draft=draft, key=key)
        if type(found.get("number")) is not int:
            raise GitHubError(0, "POST", ROUTE, "an answer without the pull request's number")
        return found

    def draft_file(self, owner: str, repo: str, branch: str, path: str, text: str | None, was: str | None, title: str, body: str, key: str) -> dict:
        """One job's file, or the goals, changed (`text` None: taken away) in the control repository, as a pull request of the engine's:
        {"number", "created", "state": open | closed | merged, "head"}. One for one `key`, whatever became of it. `was`: the blob the text was
        made from. A 409 `changed`: somebody changed the file meanwhile."""
        found = self._ask(owner, repo, "draft", branch=branch, path=path, text=text, was=was, title=title, body=body, key=key)
        if type(found.get("number")) is not int or found.get("state") not in ("open", "closed", "merged"):
            raise GitHubError(0, "POST", ROUTE, "an answer that does not say what became of the pull request")
        return found

    def close_pull(self, owner: str, repo: str, number: int, comment: str, delete_branch: bool = False) -> dict:
        """{"closed", "already", "branch_deleted"}. `comment`: why, which the forge's own reader needs."""
        found = self._ask(owner, repo, "close", number=int(number), comment=comment[:MAX_COMMENT], delete_branch=delete_branch)
        if found.get("closed") is not True:
            raise GitHubError(0, "POST", ROUTE, "an answer that does not say it is closed")
        return found

    def land(self, owner: str, repo: str, number: int, head: str, approval: str) -> str:
        """One of ASKED, or why the lane was not asked: `moved` (another head), `held`, `taken_back`, `not_open`. `approval`: the words of
        the reviewer's approval on the forge. A refusal (a draft, another base, no approver there) is a GitHubError."""
        found = self._ask(owner, repo, "land", number=int(number), head=head, approval=approval[:MAX_NOTE])
        state = found.get("state")
        if not isinstance(state, str) or not state:
            raise GitHubError(0, "POST", ROUTE, "an answer that does not say what became of it")
        return state

    def again(self, owner: str, repo: str, number: int, head: str, comment: str) -> str:
        """Its checks started once more, at `head`: closed and opened at once, `comment` on it first. `started`; `moved` (another head); or
        `closed`: it could not be opened again, and the next ask opens it. Two refusals are no fault of anybody's and are given back
        as their word, with a warning (WARNED): somebody else closed it, or its timeline has no room for another round."""
        try:
            state = self._ask(owner, repo, "again", number=int(number), head=head, comment=comment[:MAX_COMMENT]).get("state")
        except GitHubError as error:
            if error.status != 409 or error.message not in WARNED:
                raise
            print(f"::warning::{repo}#{int(number)}: its checks are not started again: {WARNED[error.message]}")
            return error.message
        if state not in ("started", "moved", "closed"):
            raise GitHubError(0, "POST", ROUTE, "an answer that does not say what became of it")
        return state

    def drop_branch(self, owner: str, repo: str, branch: str) -> bool:
        """Whether it was there. Only the engine's own kinds of branch, with no open pull request from it."""
        return self._ask(owner, repo, "drop", branch=branch).get("deleted") is True
