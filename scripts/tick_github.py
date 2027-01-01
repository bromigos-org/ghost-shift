"""What the forge's tick reads at GitHub (docs/security.md, "What the forge's
tick reads at GitHub").

On GitHub tick.yml mints the Plan's read token from the App in a step of its
own. The forge holds no key of a GitHub App, so the Plan there asks the
account broker for one (`POST /v1/tick/github`), naming the repositories that
projects.yml says still live at GitHub. The token stays in this process: it
is no step's output and in no file. It is given back at the end.

When none lives at GitHub any more, nothing is asked and nothing is read
there: '' (agents' own rule: the forge's work must not need GitHub).
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, projects, runtime  # noqa: E402

ROUTE = "/v1/tick/github"
GITHUB_API = "https://api.github.com"
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{20,4096}")


# The broker's words for what no later tick changes by itself: the company has no App for GitHub, or GitHub knows no such repository for it.
NEVER = ("no_app", "not_installed", "github_422")


class NoRead(Exception):
    """Why there is no token. The message is for the run's log; it never holds one. `never`: it is no outage, there is none to be had."""

    def __init__(self, words: str, never: bool = False):
        super().__init__(words)
        self.never = never


def at_github(path: str | None = None) -> list:
    """The repositories the tick reads at GitHub, by projects.yml."""
    try:
        registry = projects.load(path)
        if registry is None:
            raise NoRead("there is no projects.yml, so it is not known what lives at GitHub")
        return sorted(p.name for p in registry.projects if p.home == "github" and p.status not in projects.LEFT_ALONE)
    except projects.ProjectsError as error:
        raise NoRead(f"projects.yml does not load ({error}), so it is not known what lives at GitHub") from None


def read_token(cfg, path: str | None = None) -> str:
    """A token that reads the repositories still at GitHub and no other; ''
    when there is none."""
    names = at_github(path)
    return _token(cfg, {"repositories": names}) if names else ""


def leftovers_token(cfg) -> str:
    """A token that reads the tickets and runs GitHub still has of the
    control repository, for two days after the tick has changed sides: a
    scheduled run that began there files its digest there. NoRead after."""
    return _token(cfg, {"leftovers": True})


def moved_token(cfg, names: list) -> str:
    """A token that reads the tickets and pull requests these repositories
    left at GitHub when they moved to the forge, and nothing else there
    (scripts/reopen.py, which asks only while it has something to read)."""
    return _token(cfg, {"moved": sorted(names)})


def _token(cfg, wanted: dict) -> str:
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/") if cfg.accounts_source == "broker" else ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NoRead("there is no account broker to ask for the reads at GitHub (AGENT_BROKER_URL)")
    try:
        identity = brokerclient.identity_token(broker)
        request = urllib.request.Request(broker + ROUTE, method="POST", data=json.dumps({"schema": 1, **wanted}, separators=(",", ":")).encode("ascii"),
                                         headers={"Authorization": f"Bearer {identity}", "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "agent-tick-github"})
        status, data = brokerclient.answer(request)
    except brokerclient.NoToken as error:
        raise NoRead(str(error)) from None
    except OSError as error:
        raise NoRead(f"the account broker did not answer ({type(error).__name__})") from None
    token = data.get("token") if isinstance(data, dict) else None
    if status != 200 or not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        why = str(data.get("reason") or data.get("error") or "") if isinstance(data, dict) else ""
        raise NoRead(f"the account broker gave no token for the reads at GitHub (it answered {status}" + (f": {why[:200]}" if why else "") + ")", never=why in NEVER)
    brokerclient.mask(token)
    return token


def give_back(token: str) -> bool:
    """End the token now instead of within the hour, as the App's action does
    on GitHub. One that can't be is only said: it ends by itself."""
    if not token:
        return True
    request = urllib.request.Request(f"{GITHUB_API}/installation/token", method="DELETE",
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "agent-tick-github"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status == 204
    except (urllib.error.URLError, OSError, ValueError):
        return False
