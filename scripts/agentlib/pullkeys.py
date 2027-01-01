"""Which pull request is meant: where it lives and its number, never a bare
number (docs/how-it-works.md, "Reading a repository on the lab forge").

GitHub numbers a repository's issues and pull requests in one sequence, and
so does the lab forge. A repository that moves to the forge starts there at
FIRST (lab-infra docs/forgejo.md), far above GitHub's, so one number never means
two things: any below is GitHub's, from before the move. The forge's client
refuses those (agentlib/forgeread.py), and a record says the place as well,
since one that says only "12" could approve or merge the wrong one. So:

* a pull request's key is its place (`github` or `forge`), its repository,
  its kind (`pr`) and its number; an issue's is its repository, `issue` and
  its number. No two of them are ever equal;
* as text, `forge:agents!12` and `github:agents!12`;
* text from before this names no place, `control#12`: always GitHub's, never
  the forge's;
* a bare number names no place: only code that already reads one repository's
  home may hold one.

Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["GITHUB", "FORGE", "PLACES", "FIRST", "PullKey", "IssueKey", "of", "parse"]

GITHUB, FORGE = "github", "forge"
PLACES = (GITHUB, FORGE)
FIRST = 100001              # the first number of a repository that moved to the forge
_REPO = r"[A-Za-z0-9._-]{1,100}"
_NUMBER = r"[1-9][0-9]{0,9}"
_REPO_RE = re.compile(_REPO)
_KEY_RE = re.compile(rf"({GITHUB}|{FORGE}):({_REPO})!({_NUMBER})")
_OLD_RE = re.compile(rf"({_REPO})#({_NUMBER})")


def _checked(repo, number) -> None:
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo):
        raise ValueError("a key names its repository, without its owner")
    if not isinstance(number, int) or isinstance(number, bool) or not 0 < number < 10 ** 10:
        raise ValueError("a key's number is a whole number from 1")


@dataclass(frozen=True, order=True)
class PullKey:
    """One pull request. Never equal to an IssueKey, a tuple or a number."""

    place: str
    repo: str
    number: int
    kind: str = "pr"

    def __post_init__(self):
        if self.place not in PLACES or self.kind != "pr":
            raise ValueError("a pull request's key says where it lives: github or forge")
        _checked(self.repo, self.number)

    def __str__(self) -> str:
        return f"{self.place}:{self.repo}!{self.number}"


@dataclass(frozen=True, order=True)
class IssueKey:
    """One issue. Issues live on GitHub."""

    repo: str
    number: int
    kind: str = "issue"

    def __post_init__(self):
        if self.kind != "issue":
            raise ValueError("an issue's key is an issue's")
        _checked(self.repo, self.number)

    def __str__(self) -> str:
        return f"{self.repo}#{self.number}"


def of(repo: str, pull: dict) -> PullKey:
    """The key of a pull request as a client answered it: the forge's client
    says `place` and `key` on each (agentlib/forgeread.py); GitHub's says
    neither. One of the two alone, or two that disagree, is a ValueError."""
    if ("place" in pull) != ("key" in pull):
        raise ValueError("a pull request that says half of where it lives")
    found = PullKey(pull.get("place", GITHUB), repo, pull.get("number"))
    if "key" in pull and pull["key"] != str(found):
        raise ValueError("a pull request whose key is another's")
    return found


def parse(text) -> PullKey:
    """The pull request a record names. One that names no place is from
    before the forge had any: GitHub's. Raises ValueError for anything else,
    a bare number first of all."""
    if isinstance(text, str):
        found = _KEY_RE.fullmatch(text)
        if found:
            return PullKey(found.group(1), found.group(2), int(found.group(3)))
        found = _OLD_RE.fullmatch(text)
        if found:
            return PullKey(GITHUB, found.group(1), int(found.group(2)))
    raise ValueError("not a pull request's key: it names its repository and, unless it is GitHub's, its place")
