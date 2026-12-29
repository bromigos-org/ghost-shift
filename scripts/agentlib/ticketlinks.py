"""The address of a ticket or pull request, by where it lives (docs/projects.md
`home`): GitHub's own address for a repository at home on GitHub, the lab
forge's for one that moved. Never GITHUB_SERVER_URL, which says the server the
job runs on: from the evening of 26 December the tick runs on the forge, and
that variable is then the forge's for every repository.

A number below pullkeys.FIRST is always GitHub's (the forge numbers every
ticket of a moved repository from there up), so a link written before a move
still goes to GitHub. Above it, a moved repository's ticket is the forge's; a
repository whose home nobody can tell gets no link rather than a wrong one,
and so does a forge ticket while the forge's web address is not known
(business.yml `sessions.forge.web`, else the repository variable
AGENT_FORGE_WEB).

The forge's address is the lab's, and only some people can open it: it is
given only where everyone who reads the link may have it, as business.yml
`sessions.forge.readers` says (`members`). With `owners` (the default) a
forge ticket's link is left out on these shared surfaces (the tracker's
items, the status feed, the sessions) and its name kept. None of them is
public: the feed's readers are the lab's mirror, the control repository's
run artifact and Status issue, and the Command Center.

Standard library only.
"""

from __future__ import annotations

import os
import re

from . import projects, pullkeys
from .github import WEB

__all__ = ["Links", "links_from_env"]

_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_FORGE_WEB_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")


class Links:
    """`homes`: projects.load_homes()'s registry, or None when it could not be read
    (then only GitHub numbers get a link)."""

    def __init__(self, org: str, homes, forge_web: str = ""):
        self.org, self.homes = org, homes
        web = str(forge_web or "").strip().rstrip("/")
        self.forge_web = web if _FORGE_WEB_RE.fullmatch(web) else ""

    def where(self, repo: str, number) -> str:
        """`github`, `forge`, or '' (not known: no link)."""
        try:
            number = int(number or 0)
        except (TypeError, ValueError):
            return ""
        if number <= 0 or not _NAME_RE.fullmatch(str(repo or "")):
            return ""
        if number < pullkeys.FIRST:
            return "github"
        home = projects.home(self.homes, repo) if self.homes is not None else None
        if home == projects.DEFAULT_HOME:
            return "github"
        return "forge" if home == "forge" and self.forge_web else ""

    def url(self, repo: str, number, kind: str = "issues") -> str | None:
        """A ticket's (`issues`) or a pull request's (`pull`) address, or None."""
        place = self.where(repo, number)
        pull = kind in ("pull", "pulls")
        if place == "github":
            return f"{WEB}/{self.org}/{repo}/{'pull' if pull else 'issues'}/{int(number)}"
        if place == "forge":
            return f"{self.forge_web}/{self.org}/{repo}/{'pulls' if pull else 'issues'}/{int(number)}"
        return None

    def title(self, repo: str, number, kind: str = "issues") -> str:
        """What a link to it says: `GitHub: app#7`, `Lab forge: app#100007`, `Pull request: app#9`."""
        if kind in ("pull", "pulls"):
            return f"Pull request: {repo}#{number}"
        return f"{'Lab forge' if self.where(repo, number) == 'forge' else 'GitHub'}: {repo}#{number}"

    def of(self, repo: str, number, kind: str = "issues") -> list:
        """[{title, url}] for a tracker item's links, or [] when its address is not known."""
        found = self.url(repo, number, kind)
        return [{"title": self.title(repo, number, kind), "url": found}] if found else []


def links_from_env(org: str, forge_web: str = "", readers: str = "owners", environ=None) -> Links:
    """Links with projects.yml's homes as this checkout has them, and the forge's web address
    from business.yml (`forge_web`) or AGENT_FORGE_WEB, only when `readers` (business.yml
    `sessions.forge.readers`) is `members`: every reader of these surfaces may have it."""
    environ = os.environ if environ is None else environ
    try:
        homes = projects.load_homes()
    except projects.ProjectsError:
        homes = None
    return Links(org, homes, (forge_web or environ.get("AGENT_FORGE_WEB", "")) if readers == "members" else "")
