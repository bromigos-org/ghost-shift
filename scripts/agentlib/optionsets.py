"""Design option sets for the design judge's pick (docs/schedules.md, "The
design pick").

An option set is a folder of this repository, `<option_sets>/<set id>/`: a
`brief.md` (the question, the ticket, the owner's recorded directions, what
each option is) and its pictures (PNG, JPEG or WebP: renders, stills, a film's
frames as a contact sheet), each named for its option (`a-dark.png`,
`b-board-sheet.webp`). The prepare job takes the oldest set that no digest of
the job has picked yet (its marker, written by the file job, never the model),
so every set merged here is picked once, in order, and nobody has to start it.
"""

from __future__ import annotations

import re

FILE = "_option-set.json"
BRIEF = "brief.md"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
SET_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
MARKER_RE = re.compile(r"<!-- agent-design-pick set=([a-z0-9][a-z0-9._-]{0,79}) -->")


def sets(paths: list[str], root: str) -> dict[str, dict]:
    """The option sets under `root` in a tree listing: {set id: {brief, pictures}},
    a set being a folder directly under root with a brief.md; its pictures are
    the image files directly in it, in name order."""
    prefix = root.strip("/") + "/"
    found: dict[str, dict] = {}
    for path in paths:
        if not path.startswith(prefix):
            continue
        parts = path[len(prefix):].split("/")
        if len(parts) != 2 or not SET_ID.fullmatch(parts[0]):
            continue
        entry = found.setdefault(parts[0], {"brief": None, "pictures": []})
        if parts[1] == BRIEF:
            entry["brief"] = path
        elif parts[1].lower().endswith(IMAGE_SUFFIXES):
            entry["pictures"].append(path)
    return {k: {**v, "pictures": sorted(v["pictures"])} for k, v in sorted(found.items()) if v["brief"]}


def picked(bodies: list[str]) -> set[str]:
    """The sets the job's own digests already picked, by their markers."""
    return {m for body in bodies for m in MARKER_RE.findall(body or "")}


def next_set(found: dict[str, dict], done: set[str]) -> str | None:
    """The oldest set (by its id, which starts with its date) not picked yet."""
    return next((k for k in found if k not in done), None)


def option_of(path: str) -> str:
    """The option a picture shows, from its name: `a-dark.png` is A,
    `nav-b-light.png` is B (the first one-letter part), else the name."""
    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    for part in re.split(r"[-_ .]", stem):
        if len(part) == 1 and part.isalpha():
            return part.upper()
    return stem


def marker(set_id: str) -> str:
    """The digest's footer line saying which set this run picked (the file
    job writes it after the model's text was neutralised)."""
    return f"<!-- agent-design-pick set={set_id} -->"
