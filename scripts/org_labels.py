#!/usr/bin/env python3
"""The labels that decide something, as each organisation on the lab forge has
them: `ghosts/labels.json`.

On the forge a label of such a name counts only when it is the organisation's
(agentlib/decidinglabels.py), and only an administrator of the forge can make
one of those. The lab's own set-up job does it from this file (lab-infra
helm/forgejo/files/ghosts.py): it makes what is missing, and never changes or
deletes a label. The broker refuses to make one of these names in a repository
(`no_org_label`), so a name that is not in the file can't be used on the forge.

    python3 scripts/org_labels.py                 what the file lacks, exit 1 if anything
    python3 scripts/org_labels.py --write         puts it there
    python3 scripts/org_labels.py --github        asks each repository on GitHub too, for the
                                                  names its tickets may carry (GH_TOKEN)
    python3 scripts/org_labels.py --write hold:release     a new one, by name

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, decidinglabels, envfit, markers, projects, runtime, schedules, writerpick  # noqa: E402

FILE = os.path.join("ghosts", "labels.json")
GREY = "ededed"
# Names a person or the engine puts on that are in no list of the code's.
ALSO = ("agent-builder", "agent-gated-path", "agent-lab-pr", "agent-may-create", "agent-may-merge", "agent-test-runner", "agent-two-approvals", "for:coordinator", "for:lead", "hold", "proof:any",
        *(f"stop:{why}" for why in ("done", "needs-answer", "blocked", "ci", "quota", "model", "environment", "turn_limit", "out-of-scope", "failed")))
_COLOR = re.compile(r"[0-9a-f]{6}")
MOST = 50           # characters of a name, as GitHub and the forge take it


def known(cfg, jobs) -> set:
    """Every such name this checkout can tell: the code's lists, business.yml's words, and a label for each scheduled job."""
    families = markers.FAMILIES
    return {*decidinglabels.NAMES, *decidinglabels.of(cfg), *ALSO,
            *(writerpick.MODEL_PREFIX + name for name in (*families, *(model for family in families for model in writerpick.models(cfg, family)))),
            *(writerpick.EFFORT_PREFIX + level for family in families for level in writerpick.efforts(cfg, family)),
            *(envfit.LABEL_PREFIX + need for need in envfit.NEEDS), *(f"schedule:{job.id}" for job in jobs)}


def on_github(gh, cfg, names) -> dict:
    """{name: (colour, description)} of the labels that decide something, of every repository named."""
    more, found = decidinglabels.of(cfg), {}
    for repo in names:
        for label in gh.paginate(f"repos/{cfg.org}/{repo}/labels", {"per_page": 100}, max_pages=20):
            if decidinglabels.decides(label["name"], more):
                color, said = found.get(label["name"].lower(), (GREY, ""))      # the first repository that chose one
                found[label["name"].lower()] = (color if color != GREY else str(label.get("color") or GREY).lower(), said or str(label.get("description") or ""))
    return found


def read(path: str) -> list:
    with open(path, encoding="utf-8") as handle:
        found = json.load(handle)
    labels = found["labels"] if isinstance(found, dict) and set(found) == {"schema", "labels"} and found["schema"] == 1 else None
    if not isinstance(labels, list) or not all(
            isinstance(row, dict) and set(row) == {"name", "color", "description"} and all(isinstance(v, str) for v in row.values()) and 0 < len(row["name"]) <= MOST
            and row["name"] == row["name"].strip().lower() and _COLOR.fullmatch(row["color"]) and len(row["description"]) <= 200 for row in labels):
        raise ValueError(f"{path} is out of shape")
    names = [row["name"] for row in labels]
    if names != sorted(set(names)):
        raise ValueError(f"{path}: each name once, in order")
    return labels


def write(path: str, labels: list) -> None:
    rows = ",\n".join("  " + json.dumps(row, ensure_ascii=False) for row in sorted(labels, key=lambda row: row["name"]))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f'{{\n "schema": 1,\n "labels": [\n{rows}\n ]\n}}\n')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="The organisations' labels on the lab forge.")
    parser.add_argument("names", nargs="*", help="more names to have")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--github", action="store_true")
    args = parser.parse_args(argv)
    root = config.repo_root()
    cfg, path = config.load(), os.path.join(root, FILE)
    wanted = {name: (GREY, "") for name in known(cfg, schedules.load_all(os.path.join(root, "schedules")))}
    more = decidinglabels.of(cfg)
    for name in args.names:
        if not decidinglabels.decides(name, more):
            print(f"{name} decides nothing: a repository's own label will do, and the broker makes it")
            return 2
        wanted[name.strip().lower()] = (GREY, "")
    if args.github:
        wanted.update(on_github(runtime.github_from_env("GH_TOKEN"), cfg, sorted({cfg.control_repo, *projects.load().names()})))
    there = read(path) if os.path.exists(path) else []
    lacks = {name: how for name, how in wanted.items() if name not in {row["name"] for row in there}}
    if args.write:
        write(path, there + [{"name": name, "color": color, "description": description[:200]} for name, (color, description) in lacks.items()])
        read(path)
    print(f"{len(there)} in {FILE}, {len(lacks)} {'added' if args.write else 'missing'}" + "".join(f"\n  {name}" for name in sorted(lacks)))
    return 1 if lacks and not args.write else 0


if __name__ == "__main__":
    sys.exit(main())
