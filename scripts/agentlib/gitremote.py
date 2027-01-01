"""Which git server a repository's commits come from, and the one token that
may go there (#2861).

Two servers hold repositories: GitHub, and the lab's forge for those that
moved (`home: forge` in projects.yml). Which one follows the repository's
home, never the place where the job runs: a runner on the forge sets
GITHUB_SERVER_URL to the forge, where a repository that stayed at GitHub is
not, and the other way round.

Each token belongs to one server: GH_TOKEN to GitHub, FORGE_GIT_TOKEN to the
forge. The token is chosen by the address and git is told of it for that
server alone, so a wrong address, or a host a server redirects to, is shown
none. (Git follows a redirect as before: a renamed repository at GitHub is one.)

Imports repohome alone besides the standard library.
"""

from __future__ import annotations

import os
import re

from . import repohome

__all__ = ["NoRemote", "GITHUB", "FORGE_ADDRESS", "FORGE_TOKEN", "url", "token_for", "server_of", "sign_in", "forge"]

GITHUB = "https://github.com"
FORGE_ADDRESS = "FORGE_INTERNAL_URL"    # the forge's runners set it for every job (lab-infra helm/business, helm/forgejo)
FORGE_TOKEN = "FORGE_GIT_TOKEN"         # reads one repository, for one step
_ADDRESS = re.compile(r"https?://[a-z0-9][a-z0-9.-]{0,252}(:[0-9]{1,5})?")
_NAME = re.compile(r"(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}")
# A helper, not an `http.<server>.extraheader`: after a redirect to another
# host git still sends that header with its later requests there.
_HELPER = '!f() { echo username=x-access-token; printf "password=%s\\n" "$AGENT_GIT_TOKEN"; }; f'


class NoRemote(ValueError):
    """There is no server to go to for this repository, with the reason."""


def forge(environ=None) -> str:
    """The forge's address for this job, or ''."""
    found = ((os.environ if environ is None else environ).get(FORGE_ADDRESS) or "").strip().rstrip("/")
    host = found.partition("://")[2].partition(":")[0].rstrip(".")
    return found if _ADDRESS.fullmatch(found) and host != "github.com" and not host.endswith(".github.com") else ""


def url(org: str, repo: str, homes, environ=None) -> str:
    """The repository's address. `homes`: repohome.load_homes's, or None when projects.yml could not be read."""
    if not (_NAME.fullmatch(org or "") and _NAME.fullmatch(repo or "")):
        raise NoRemote("not a repository name")
    home = repohome.home(homes, repo)
    if home == "github":
        return f"{GITHUB}/{org}/{repo}.git"
    if home != "forge":
        raise NoRemote(f"nobody knows where {org}/{repo} lives (projects.yml), so no commits are fetched or pushed")
    server = forge(environ)
    if not server:
        raise NoRemote(f"{org}/{repo} lives on the lab's forge, and this job has no way there ({FORGE_ADDRESS} is not set)")
    return f"{server}/{org}/{repo}.git"


def _apart(env) -> None:
    ours = (env.get(FORGE_TOKEN) or "").strip()
    if ours and ours == (env.get("GH_TOKEN") or "").strip():
        raise NoRemote(f"{FORGE_TOKEN} and GH_TOKEN are the same token, and each is for one server alone")


def token_for(address: str, environ=None) -> str:
    """The token for the server of this address, or '' for any other. The forge's own must be there."""
    env = os.environ if environ is None else environ
    _apart(env)
    server = forge(env)
    if server and address.startswith(server + "/"):
        token = (env.get(FORGE_TOKEN) or "").strip()
        if not token:
            raise NoRemote(f"this step has no token for the lab's forge ({FORGE_TOKEN} is not set)")
        return token
    return (env.get("GH_TOKEN") or "").strip() if address.startswith(GITHUB + "/") else ""


def server_of(token: str, environ=None) -> str:
    """The one server this token may be shown to. A token nobody named as the forge's is GitHub's."""
    env = os.environ if environ is None else environ
    _apart(env)
    if token and token == (env.get(FORGE_TOKEN) or "").strip():
        server = forge(env)
        if not server:
            raise NoRemote(f"this is the forge's token, and this job has no way there ({FORGE_ADDRESS} is not set)")
        return server
    return GITHUB


def sign_in(token: str, environ=None) -> tuple[tuple[str, str], dict]:
    """((git's setting, its value), the variables with it): how git shows this token to its own server, and to no other. A
    refused token is a refusal: no program of the machine is asked for another (GIT_ASKPASS)."""
    return (f"credential.{server_of(token, environ)}.helper", _HELPER), {"AGENT_GIT_TOKEN": token, "GIT_ASKPASS": ""}
