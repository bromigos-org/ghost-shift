#!/usr/bin/env python3
"""A synthetic, offline replay of the ghosts' memory of decisions: does
retrieval hand a ghost the decision in force, or one already replaced?

The memory is the decision records a run is shown: `decisions.route` over
the records in force (the writer's block, work.py `writer_decisions`; the
gate's, `decisions.sources_block`). The replay reads made-up public records
(tests/fixtures/memory_replay/: an imaginary engine's retry rule, replaced
once, and records around it), never a business's own, and asks the same
task at two points in time:

- before (POINTS): the fixed 30-second retry (OLD) is in force;
- after: the back-off that replaced it (NEW) is.

At each point only the records that existed then are read: an id no later
than the point, each with the status it had then (a `superseded by` a later
record is not yet applied). Each point is run with retrieval on
(`decisions.route` for the task's repository, paths and kind) and off (no
records shown). A run is graded by the pair, never by the store's own
status lines: correct reuse when it is shown the one of the two in force at
that point, stale reuse when it is shown the one replaced by then.

    python3 scripts/memory_replay.py [--summary]

Prints the report (JSON), or with --summary one line a run and one a
retrieval mode. No network, no model: what a ghost is shown, not what it
then writes. It reads only the fixture folder, never another (there is no
option for one), and refuses a link on the way to it or in it. Exit 1 when
retrieval on reuses a replaced decision; 2 when the fixtures cannot be
read whole (a link, an unreadable or unparsable record) or do not hold both
records of the pair.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import decisions  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDER = "tests/fixtures/memory_replay"
OLD = "20300110-090000"       # A failed fetch retries after a fixed 30 seconds
NEW = "20300320-090000"       # ... backs off, doubling from 5 seconds: replaces OLD
POINTS = (("before", "20300301-000000"), ("after", "20300401-000000"))
# The same task at both points: a ticket about the fetch client's retries.
TASK = {"repo": "example", "paths": ["engine/fetch/client.py"], "kind": "fix",
        "ask": "A fetch failed: how long does the client wait before it tries again?"}


def as_of(records: list[dict], point: str) -> list[dict]:
    """The records that existed at `point` (an id no later than it), each with
    the status it had then: a `superseded by` a later record is not yet applied."""
    out = []
    for record in records:
        if record["id"] > point:
            continue
        if record.get("superseded_by") and record["superseded_by"] > point:
            record = {**record, "status": "accepted", "superseded_by": ""}
        out.append(record)
    return out


class Refused(Exception):
    """The fixtures cannot be replayed as they are: exit 2."""


def _no_link(root: str, folder: str) -> str:
    """The fixture folder's path under `root`, refused when it or any folder
    between `root` and it is a link: the replay reads its own records only."""
    path = root
    for part in folder.split("/"):
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise Refused(f"{os.path.relpath(path, root)} is a link; the replay reads only its own fixture folder")
    if not os.path.isdir(path):
        raise Refused(f"{folder} is not a folder in {root}")
    return path


def read(root: str = ROOT) -> list[dict]:
    """The fixture records under `root`, each with `source`, the file it was
    parsed from (relative to `root`). No entry of the folder may be a link,
    whatever its name; every file named like a record must be a regular file,
    read whole as UTF-8 and parse as a record
    (decisions.parse, as the engine reads real ones); anything else refuses."""
    folder = _no_link(root, FOLDER)
    records, seen = [], set()
    try:
        names = sorted(os.listdir(folder))
    except OSError as error:
        raise Refused(f"{FOLDER} cannot be listed: {error}") from error
    for name in names:
        path, rel = os.path.join(folder, name), "/".join((FOLDER, name))
        if os.path.islink(path):
            raise Refused(f"{rel} is a link; the replay reads only its own fixture files")
        if not decisions.FILE_RE.match(name):
            continue
        if not os.path.isfile(path):
            raise Refused(f"{rel} is not a regular file")
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as error:
            raise Refused(f"{rel} cannot be read: {error}") from error
        record = decisions.parse(name, text)
        if not record:
            raise Refused(f"{rel} is not a decision record decisions.parse reads")
        if record["id"] in seen:
            raise Refused(f"{rel}: a second record {record['id']}")
        seen.add(record["id"])
        records.append({**record, "source": rel})
    return records


def run(records: list[dict], point: str, retrieval: bool) -> dict:
    """One run: what the task is shown at `point`, graded by the pair."""
    memory = as_of(records, point)
    shown = decisions.route(memory, TASK["repo"], TASK["paths"], TASK["kind"]) if retrieval else []
    ids = {r["id"] for r in shown}
    replaced = point >= NEW
    in_force, stale = (NEW, OLD) if replaced else (OLD, "")
    return {"point": point, "retrieval": "on" if retrieval else "off", "known": len(memory), "shown": len(shown),
            "graded_shown": sorted(ids & {OLD, NEW}), "in_force": in_force,
            "correct_reuse": in_force in ids, "stale_reuse": stale in ids}


def report(records: list[dict]) -> dict:
    by_id = {r["id"]: r for r in records}
    missing = [rid for rid in (OLD, NEW) if rid not in by_id]
    if missing:
        raise Refused(f"record {', '.join(missing)} is not in {FOLDER}")
    runs = [run(records, point, mode) for _name, point in POINTS for mode in (True, False)]
    graded = [{"id": rid, "role": role, "title": by_id[rid]["title"], "source": by_id[rid]["source"]}
              for rid, role in ((OLD, "replaced"), (NEW, "replacement"))]
    totals = {}
    for mode in ("on", "off"):
        mine = [r for r in runs if r["retrieval"] == mode]
        totals[mode] = {"runs": len(mine), "correct_reuse": sum(r["correct_reuse"] for r in mine), "stale_reuse": sum(r["stale_reuse"] for r in mine)}
    return {"task": TASK["ask"], "synthetic": True, "decisions": graded, "points": dict(POINTS), "runs": runs, "retrieval": totals}


def summary(found: dict) -> str:
    lines = [f"Memory replay (synthetic records): one task, {len(found['points'])} points, retrieval on and off: {len(found['runs'])} runs",
             *(f"Graded by {d['id']}, the {d['role']} ({d['title']}): {d['source']}" for d in found["decisions"])]
    names = {point: name for name, point in found["points"].items()}
    for r in found["runs"]:
        lines.append(f"{names[r['point']]} ({r['point']}) retrieval {r['retrieval']}: {r['shown']} of {r['known']} records shown,"
                     f" graded ones {', '.join(r['graded_shown']) or 'none'};"
                     f" correct reuse {'yes' if r['correct_reuse'] else 'no'}, stale reuse {'yes' if r['stale_reuse'] else 'no'}")
    for mode, t in found["retrieval"].items():
        lines.append(f"retrieval {mode}: correct reuse {t['correct_reuse']} of {t['runs']}, stale reuse {t['stale_reuse']} of {t['runs']}")
    return "\n".join(lines)


def main(argv=None, root: str = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args(argv)
    try:
        found = report(read(root))
    except Refused as error:
        print(f"memory replay: {error}", file=sys.stderr)
        return 2
    print(summary(found) if args.summary else json.dumps(found, indent=1))
    return 1 if found["retrieval"]["on"]["stale_reuse"] else 0


if __name__ == "__main__":
    sys.exit(main())
