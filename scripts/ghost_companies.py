#!/usr/bin/env python3
"""The company map for people's own ghost (docs/tickets.md, "From ghost on a
desktop"): which of this business's repositories file tickets into which of
its tracker's projects, made from business.yml so it never drifts from what
the system itself does.

    scripts/ghost_companies.py            write ghost-companies.json
    scripts/ghost_companies.py --check    exit 1 when the file is not what business.yml makes
    scripts/ghost_companies.py --print    print it instead

ghost reads the map (its `tickets.companies`; ghost's packages/tickets
places.js): a folder whose git remote is in one of `orgs`, and not in
`exclude_repos`, files into that company; of its projects, the one whose
`default_repo` or `repos` names the repository, else any. `people` maps each
GitHub login to its Plane display name, for the person's desktop to find their
own key's name. The company's id
is the business's name in lower case, the name the account broker's ghost
tickets port knows it by (`GET /v1/ghost/hello`, `companies`). Nothing here
is secret: it is what business.yml already says, with nothing of the lab.
The desktop's ghost setup command fetches it with the person's own GitHub login.

Only a business with a Plane takes tickets from ghost (the broker's port
files into Plane); without one there is no map, and --check wants none.
Standard library only.
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from agentlib import config  # noqa: E402

FILE = "ghost-companies.json"


def company_map(cfg) -> dict | None:
    """The map's JSON for this business, or None without a Plane."""
    plane = cfg.plane
    if plane is None:
        return None
    # business.yml's exclude_repos, as they are. The control repository is
    # not added, though the agents never work in it: its tickets are this
    # business's like any other's.
    exclude = list(cfg.exclude_repos)
    projects = []
    for project in plane.projects:
        entry = {"id": project.identifier, "default_repo": project.default_repo, "repos": []}
        if project.identifier == plane.create_project:
            projects.insert(0, entry)    # where the system's own items go first: ghost asks in this order
        else:
            projects.append(entry)
    # Who is who (business.yml `people`): each GitHub login with a Plane name,
    # so a person's desktop finds their own name, and with it their own key
    # (the broker files a key's tickets as that member). ghost itself reads
    # no further than the projects.
    people = {login: names["plane"] for login, names in sorted(cfg.people.items()) if names.get("plane")}
    return {"schema": 1, "companies": [{
        "id": cfg.business.lower(),
        "name": cfg.business,
        "orgs": [cfg.org],
        "exclude_repos": exclude,
        "projects": projects,
        "people": people,
    }]}


def render(cfg) -> str | None:
    made = company_map(cfg)
    return None if made is None else json.dumps(made, indent=2) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--check", action="store_true")
    how.add_argument("--print", action="store_true")
    args = ap.parse_args(argv)
    root = config.repo_root()
    text = render(config.load())
    path = os.path.join(root, FILE)
    if args.print:
        sys.stdout.write(text or "")
        return 0
    have = open(path, encoding="utf-8").read() if os.path.exists(path) else None
    if args.check:
        if have == text:
            return 0
        print(f"{FILE} is not what business.yml makes: run scripts/ghost_companies.py" if text else f"{FILE}: this business has no Plane, so no map", file=sys.stderr)
        return 1
    if text is None:
        if have is not None:
            os.remove(path)
        print(f"no Plane in business.yml: no {FILE}")
        return 0
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(f"wrote {FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
