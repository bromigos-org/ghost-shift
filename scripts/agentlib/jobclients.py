"""The client a scheduled job's steps read and write the engine's own records
with, whichever side they run on (docs/schedules.md, "On the lab forge").
Every other repository goes by agentlib/homes.py `by_pass`.

* `control`: the engine's own records in the control repository. On GitHub the
  job's own token, as ever. In a run on the forge they are the forge's
  (`ForgeControl`): read as above, and written by the account broker as the
  engine's account, with this run's second pass (FORGE_RECORDS_PASS_FILE).

A step on the forge may run twice for one start (its first try's machine
died). So what it makes has a key of the start's, not of the run's, and the
broker finds the first try's.

Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import re

from . import brokerclient, homes, runtime
from .forgewrite import ForgeWrite
from .github import GitHubError

__all__ = ["control", "ForgeControl", "RECORDS_PASS", "digest"]

RECORDS_PASS = "FORGE_RECORDS_PASS_FILE"
# When a digest was written is in its title, and a second try writes it later.
_WHEN_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}Z?)?)?")


def control(cfg):
    if not brokerclient.on_forge():
        return runtime.github_from_env("CONTROL_TOKEN")
    # The forge's half asks GitHub for nothing: a read that would, fails.
    return ForgeControl(homes.by_pass(_NoGitHub(), cfg), ForgeWrite.with_pass(os.environ.get("AGENT_BROKER_URL", ""), RECORDS_PASS),
                        cfg.org, cfg.control_repo, runtime.env("RUN_START"))


def digest(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class _NoGitHub:
    """In GitHub's place, where nothing may be asked of it."""

    def __getattr__(self, name):
        if name.startswith("_"):          # what a caller keeps on its client is not there until it was kept
            raise AttributeError(name)

        def refused(*_args, **_kwargs):
            raise GitHubError(0, name, "", "GitHub is not asked here: the control repository's records are the lab forge's")
        return refused


class ForgeControl:
    """The control repository's records on the lab forge, under the names and answers of agentlib/github.py. No other repository."""

    def __init__(self, reads, writes, org: str, repo: str, start: str):
        if not re.fullmatch(r"st-[0-9a-f]{32}", start or ""):
            raise ValueError("RUN_START is not a start's id: a filing step on the forge is a step of a chain")
        self._reads, self._writes, self._where, self._start = reads, writes, (org.lower(), repo.lower()), start

    def _ours(self, owner: str, repo: str) -> tuple:
        if (str(owner).lower(), str(repo).lower()) != self._where:
            raise GitHubError(403, "control", f"{owner}/{repo}", "this client is the control repository's alone")
        return owner, repo

    def _key(self, *what) -> str:
        return hashlib.sha256("\n".join((self._start, *map(str, what))).encode("utf-8")).hexdigest()

    def create_issue(self, owner, repo, title, body, labels, assignees=None) -> dict:
        """One for each title and start, whatever its text; nobody is assigned (the broker's rule for such a one). A record's titles are
        a run's own: its digest, that digest's parts by number, a state issue. The tickets it files have another client
        (schedule.py `filer`), where the repository and the text count too."""
        made = self._writes.create_issue(*self._ours(owner, repo), title, body, labels, key=self._key("issue", _WHEN_RE.sub("", title)))
        if isinstance(made.get("body"), str) and made["body"].strip() != body.strip():
            print(f"::warning::#{made.get('number')} is what an earlier try of this run filed, and it stays as that try wrote it: this try would have said something "
                  "else (what it read had changed). What it asks of the tick is what stands there", flush=True)
        return made

    def comment(self, owner, repo, number, body) -> dict:
        return self._writes.comment(*self._ours(owner, repo), number, body, key=self._key("comment", int(number), body))

    def close_issue(self, owner, repo, number, reason="completed") -> dict:
        return self._writes.close_issue(*self._ours(owner, repo), number, reason)

    def ensure_label(self, owner, repo, name, color, description) -> None:
        self._writes.ensure_label(*self._ours(owner, repo), name, color, description)

    def update_issue(self, owner, repo, number, body, was: str) -> dict:
        """The text of one of the engine's state issues, and nothing else. `was`: the digest of the text it was made from
        (`digest`); the broker refuses when the issue says something else by now."""
        return self._writes.update_issue(*self._ours(owner, repo), number, body, was=was)

    def lives_on_forge(self, repo: str) -> bool:
        """homes.py `on_forge` asks this by the repository's name alone."""
        return str(repo).lower() == self._where[1]

    def delete_run_artifacts(self, *_args) -> None:
        """A run on the forge leaves none: its files are its chain's."""

    def __getattr__(self, name):
        if name.startswith("_"):          # what a caller keeps on its client is not there until it was kept
            raise AttributeError(name)
        found = getattr(self._reads, name)
        if not callable(found):
            return found

        def read(owner, *args, **kwargs):
            # An address, for the few reads and the one act by address: the reader looks at what it names, and refuses a write.
            if name not in ("get", "request", "paginate", "text", "graphql"):
                self._ours(owner, *args[:1])
            return found(owner, *args, **kwargs)
        return read
