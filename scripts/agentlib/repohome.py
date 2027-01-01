"""Where each repository lives: `home: github` or `home: forge` in
projects.yml (docs/projects.md), and nothing else of that file.

A module of its own, because the merge queue's lane decides by it where a
commit lands: it imports agentlib/miniyaml.py alone, so those two files are
all that has to be guarded, where agentlib/projects.py brings twenty more
(tests/test_repohome.py holds that). projects.py reads `home` through this and
checks the rest of the file.
"""

from __future__ import annotations

import difflib
import os
from dataclasses import dataclass

from . import miniyaml

__all__ = ["HOMES", "DEFAULT_HOME", "ProjectsError", "Homes", "load_homes", "home"]

# agentlib/pullkeys.py names the same places in a pull request's key.
HOMES = ("github", "forge")
DEFAULT_HOME = "github"


class ProjectsError(ValueError):
    pass


@dataclass(frozen=True)
class Lives:
    name: str
    home: str


@dataclass(frozen=True)
class Homes:
    projects: tuple[Lives, ...] = ()


def read(path: str) -> str | None:
    """projects.yml's text, or None: this business has none. A file that is there and can't be read raises."""
    try:
        try:
            os.lstat(path)
        except FileNotFoundError:       # nothing of that name in a folder that is there; not even a link to nowhere
            os.stat(os.path.dirname(path) or ".")
            return None
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as error:
        raise ProjectsError(f"projects.yml could not be read ({type(error).__name__})") from None


def home_of(where: str, entry: dict) -> str:
    odd = next((key for key in entry if key != "home" and difflib.SequenceMatcher(None, key.lower(), "home").ratio() >= 0.7), None)
    if odd is not None:
        raise ProjectsError(f"{where}.{odd} is no key here: is it `home`?")
    found = entry.get("home", DEFAULT_HOME)
    if found not in HOMES:
        raise ProjectsError(f"{where}.home must be one of {', '.join(HOMES)}")
    return found


def load_homes(path: str) -> Homes:
    """Every repository projects.yml names, with its home. A business that
    has no such file never moved one: none. Whoever fetches the file from
    elsewhere must take a failed fetch for an error, not for none. One that
    can't be read, or says no home that can be told, raises, and so does
    a misspelt `home`. Any other key it doesn't know is projects.py's to refuse."""
    text = read(path)
    if text is None:
        return Homes()
    try:
        projects = miniyaml.loads(text).get("projects")
    except miniyaml.YamlError as error:
        raise ProjectsError(f"projects.yml: {error}") from None
    if not isinstance(projects, dict) or not projects or not all(isinstance(entry, dict) for entry in projects.values()):
        raise ProjectsError("projects.yml: `projects` must be a mapping of repository names")
    if len({name.lower() for name in projects}) != len(projects):
        raise ProjectsError("projects.yml: a repository is listed twice (names are compared without case)")
    return Homes(tuple(Lives(name, home_of(f"projects.{name}", entry)) for name, entry in projects.items()))


def home(registry, name: str) -> str | None:
    """Where the repository's code and pull requests live, or None: nobody
    knows, and whoever asks holds that repository's work. Not known: projects.yml
    did not load (`registry` None), or, while any entry says it has moved, a
    name it doesn't list, which could be a moved one whose entry
    was renamed or taken out. Where nothing has moved, an unlisted one is on
    GitHub, as before. `registry`: `load_homes`'s, or projects.py's own."""
    if registry is None:
        return None
    for project in registry.projects:
        if project.name.lower() == name.lower():
            return project.home
    return None if any(project.home != DEFAULT_HOME for project in registry.projects) else DEFAULT_HOME
