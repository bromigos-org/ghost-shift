"""Where each repository of a business lives: on GitHub, or on the lab's own
forge (docs/security.md, "Where a repository lives").

projects.yml is the one place that is written (`home`, scripts/agentlib/
projects.py). The broker has no checkout of it, so the tick says it, every
tick, with its own identity token (`POST /v1/homes`), and what it says
replaces what it said before:

    {"schema": 1, "homes": {"agents": "forge", "site": "github"}}
    {"schema": 1, "homes": null}      projects.yml could not be read

`public` beside it names those of `homes` that are public on GitHub, which
`public` answers. One it does not name counts as private, and so does every
one until the first tick after a restart: this part is not kept on disk.

`home_of(business, "<owner>/<name>")` is "github", "forge" or None. None is
*not known*, and whoever asks opens neither place: a guess could be the old
copy. It is None when

  * no tick of the business ever said it (`told` is False then: a business
    whose engine is older than this, which moved nothing);
  * the last tick could not read projects.yml;
  * the last word is older than MAX_AGE_SECONDS;
  * the owner is not the business's own;
  * the repository is not listed while one of the business's has moved: its
    entry may have been renamed or taken out. While none has moved, one that
    is not listed is on GitHub, as projects.py `home` says it. A repository
    that moved counts as moved until projects.yml says `github` for it by
    name: its entry taken out is not a move back.

One run of the tick says it once, and only a run newer than the last one
heard: a tick that is run again carries the projects.yml of its own day, and
would move a repository back by accident. GitHub's runs and the forge's are
counted apart (the forge's numbers start at 1), so the first tick after the
switch (ticks.py) is heard, and an old run of either side never is.

Standard library only; broker.py imports it.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass

__all__ = ["Homes", "HOMES", "MAX_AGE_SECONDS", "MAX_BODY_BYTES", "parse_homes"]

GITHUB, FORGE = "github", "forge"
HOMES = (GITHUB, FORGE)
# Ticks come minutes apart. A lab with none for this long has other trouble,
# and a move made meanwhile would not be known here.
MAX_AGE_SECONDS = 6 * 3600
MAX_SKEW_SECONDS = 120             # a clock set back by more: when it was said is not known
MAX_REPOSITORIES = 500
MAX_BODY_BYTES = 64 * 1024
_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_BUSINESS_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


def _homes(value) -> dict | None:
    """{name in small letters: home}; ValueError when it is not that."""
    if value is None:
        return None
    if not isinstance(value, dict) or len(value) > MAX_REPOSITORIES:
        raise ValueError("homes")
    out = {}
    for name, home in value.items():
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or home not in HOMES or name.lower() in out:
            raise ValueError("homes")
        out[name.lower()] = home
    return out


def _once(pairs: list) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key twice")
    return out


def parse_homes(body: bytes) -> tuple:
    """(True, {name: home} or None, the public ones' names) of a tick's body,
    or (False, None, ())."""
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_once)
        if not isinstance(data, dict) or set(data) - {"public"} != {"schema", "homes"} or data["schema"] != 1 or isinstance(data["schema"], bool):
            return False, None, ()
        homes, public = _homes(data["homes"]), data.get("public", [])
        if not isinstance(public, list) or not all(isinstance(name, str) and name.lower() in (homes or {}) for name in public):
            return False, None, ()
        return True, homes, tuple(sorted({name.lower() for name in public}))
    except (ValueError, RecursionError):
        return False, None, ()


@dataclass(frozen=True)
class Said:
    """What a business's tick last said."""

    homes: dict | None = None       # {name: home}; None: projects.yml could not be read
    at: float = 0.0
    runs: tuple = ()                # ((side, the newest run of its tick heard), ...)
    moved: tuple = ()               # the names last said to be on the forge and not said to be back
    public: tuple = ()              # the names said to be public; never on disk


class Homes:
    """What each business's tick last said. `owners`: {business: the owner
    of its repositories}."""

    def __init__(self, owners: dict):
        self._owners = {business: owner.lower() for business, owner in owners.items()}
        self._lock = threading.Lock()
        self._said: dict = {}

    def told(self, business: str) -> bool:
        with self._lock:
            return business in self._said

    def said(self, business: str, now: float) -> dict:
        """For /v1/observe: whether a tick ever said it, whether it is known now, when it was said, and what is on the forge."""
        with self._lock:
            said = self._said.get(business)
        if said is None:
            return {"told": False}
        return {"told": True, "known": said.homes is not None and -MAX_SKEW_SECONDS <= now - said.at < MAX_AGE_SECONDS, "at": int(said.at), "moved": list(said.moved)}

    def home_of(self, business: str, repository: str, now: float) -> str | None:
        owner, _, name = repository.lower().partition("/")
        with self._lock:
            said = self._said.get(business)
        if (said is None or said.homes is None or not _NAME_RE.fullmatch(name) or owner != self._owners.get(business)
                or not -MAX_SKEW_SECONDS <= now - said.at < MAX_AGE_SECONDS):
            return None
        return said.homes.get(name) or (None if said.moved else GITHUB)

    def places(self, business: str, now: float) -> dict | None:
        """For a run that reads its company's other repositories: which are at
        GitHub now and which have moved, {"owner", "github": [name], "forge":
        [name]}. None while none has moved. One in neither list is not known
        (`home_of`), and with an old word that is every one that hasn't moved."""
        with self._lock:
            said = self._said.get(business)
        if said is None or not said.moved:
            return None
        owner = self._owners.get(business, "")
        here = [name for name in sorted(said.homes or {}) if name not in said.moved and self.home_of(business, f"{owner}/{name}", now) == GITHUB]
        return {"owner": owner, "github": here, "forge": sorted(said.moved)}

    def public(self, business: str, repository: str, now: float) -> bool:
        """Did the last tick, not long ago, say this one is public?"""
        owner, _, name = repository.lower().partition("/")
        with self._lock:
            said = self._said.get(business)
        return (said is not None and -MAX_SKEW_SECONDS <= now - said.at < MAX_AGE_SECONDS
                and owner == self._owners.get(business, "").lower() and name in said.public)

    def replace(self, business: str, homes: dict | None, run: int, now: float, side: str = GITHUB, public: tuple = ()) -> list | None:
        """The tick's word, in place of its last. The moves in it, as
        [(name, from, to)] with None for not known; None when this run or a
        newer one has already spoken, and nothing is taken."""
        with self._lock:
            last = self._said.get(business, Said())
            runs = dict(last.runs)
            if run <= runs.get(side, 0):
                return None
            runs[side] = run
            back = {name for name, home in (homes or {}).items() if home == GITHUB}
            moved = {name for name, home in (homes or {}).items() if home == FORGE} | (set(last.moved) - back)
            # Cut at as many as a list may hold: one name left is enough for an unlisted one to be not known.
            self._said[business] = Said(homes, now, tuple(sorted(runs.items())), tuple(sorted(moved, key=lambda name: (name not in (homes or {}), name))[:MAX_REPOSITORIES]), tuple(public))
        old, new = last.homes or {}, homes or {}
        return [(name, old.get(name), new.get(name)) for name in sorted({*last.moved, *moved}) if old.get(name) != new.get(name)]

    def snapshot(self, now: float) -> dict:
        """For the state file: names of repositories and where they live."""
        with self._lock:
            return {business: {"owner": self._owners[business], "homes": said.homes, "at": said.at, "runs": dict(said.runs), "moved": list(said.moved)}
                    for business, said in self._said.items()}

    def restore(self, data: dict, now: float) -> int:
        """Read a snapshot back, held to its shape. One past its age is kept:
        the business has spoken, and what it said is not known any more. One
        of another owner than the business's now is not its word."""
        kept = {}
        for business, entry in data.items():
            if isinstance(entry, dict) and "run" in entry and "runs" not in entry:      # written before the forge had a tick
                entry = {**{key: value for key, value in entry.items() if key != "run"}, "runs": {GITHUB: entry["run"]}}
            if not isinstance(business, str) or not _BUSINESS_RE.fullmatch(business) or not isinstance(entry, dict) or set(entry) != {"owner", "homes", "at", "runs", "moved"}:
                raise ValueError("homes")
            at, runs, moved = entry["at"], entry["runs"], entry["moved"]
            if (isinstance(at, bool) or not isinstance(at, (int, float)) or not isinstance(runs, dict) or set(runs) - set(HOMES)
                    or not all(isinstance(run, int) and not isinstance(run, bool) and run >= 0 for run in runs.values())
                    or not isinstance(moved, list) or not all(isinstance(name, str) and _NAME_RE.fullmatch(name) for name in moved)):
                raise ValueError("homes")
            said = Said(_homes(entry["homes"]), float(at), tuple(sorted(runs.items())), tuple(moved))
            if entry["owner"] == self._owners.get(business):
                kept[business] = said
        with self._lock:
            self._said = kept
        return len(kept)
