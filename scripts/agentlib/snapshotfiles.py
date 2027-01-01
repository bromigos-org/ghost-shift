"""A job's snapshot of a repository, as files (docs/schedules.md, "What a
job reads"): `<repo>.json`, and beside it `<repo>.closed.json` when more was
closed in the window than the first file lists for the model.

The model reads the newest of a long list and its true counts
(`closed_counts`); code that counts reads every one, through `load`. Until
2026-12-24 there was one list of the newest 300: a day's worth in a busy
repository, that the week's and the retro's numbers took for 14 days.
Standard library only.
"""

from __future__ import annotations

import json
import os

__all__ = ["CLOSED", "split", "load", "closed_key", "unread"]

CLOSED = ".closed.json"


def closed_key(data: dict) -> str | None:
    """`closed_in_last_<n>_days`, the snapshot's list of what was closed."""
    return next((key for key in data if key.startswith("closed_in_last_")), None)


def unread(data: dict, *parts: str) -> bool:
    """Could one of these parts of the snapshot (`_open`, `_closed`, `_runs`) not be fetched? Its list is empty then, which says
    nothing about the repository: whoever counts it says "not known"."""
    return any(str(problem).startswith(tuple(f"{part}:" for part in parts)) for problem in data.get("could_not_fetch") or [])


def split(data: dict, most: int) -> tuple[dict, dict | None]:
    """(what `<repo>.json` holds, what `<repo>.closed.json` does): the
    first with the newest `most` closed ones, the second with all of them,
    or None when the first has them all."""
    key = closed_key(data)
    if key is None or len(data[key]) <= most:
        return data, None
    return {**data, key: data[key][:most]}, {"repository": data.get("repository"), key: data[key]}


def load(data_dir: str, name: str) -> dict:
    """The snapshot of repository `name`, with every closed one."""
    with open(os.path.join(data_dir, f"{name}.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    try:
        with open(os.path.join(data_dir, name + CLOSED), encoding="utf-8") as handle:
            data.update({key: rows for key, rows in json.load(handle).items() if key.startswith("closed_in_last_")})
    except FileNotFoundError:
        pass
    return data
