"""Which skill and knowledge files a writer read, and whether they helped
(docs/how-it-works.md, "Skills that earn their place").

The work run's transcript lines already name each file the model read with
its Read tool (agentlib/transcript.py). `Reads` keeps the ones that are
skill or knowledge files (agentlib/provenance.py `is_knowledge`); the run
reports them, and the finish job writes them on the Runs ledger
(markers.skills_line). The shift doctor's `skill_use` check counts, over
DAYS, each skill on the default branches: how often it was read, and how
often the run that read it was approved at its first review; a skill no run
read in DAYS is proposed for deletion. A file read through a shell command
(`cat`) is not seen. Standard library only.
"""

from __future__ import annotations

import re

from . import provenance

__all__ = ["Reads", "checked", "usage", "DAYS", "MAX_READ"]

DAYS = 30
MAX_READ = 20
_PATH = re.compile(r"[A-Za-z0-9._/+-]{1,255}")


class Reads:
    """The skill and knowledge files a session read, in the order first read."""

    def __init__(self):
        self.paths: list[str] = []

    def add(self, line) -> None:
        if not isinstance(line, dict) or line.get("kind") != "read":
            return
        path = str(line.get("path") or "").lstrip("/")
        if _PATH.fullmatch(path) and ".." not in path.split("/") and provenance.is_knowledge(path) and path not in self.paths \
                and len(self.paths) < MAX_READ:
            self.paths.append(path)


def checked(value) -> list[str]:
    """The run's report of what it read, read strictly ([] for anything else)."""
    if not isinstance(value, list):
        return []
    out = [p for p in value if isinstance(p, str) and _PATH.fullmatch(p) and ".." not in p.split("/") and provenance.is_knowledge(p)]
    return list(dict.fromkeys(out))[:MAX_READ]


def usage(skills: list[dict], reads: list[dict], first_pass: dict) -> dict:
    """Each skill's record: `skills` [{repo, path}] on the default branches;
    `reads` [{repo, issue, paths}] from the Runs ledger's skills lines of
    DAYS; `first_pass` {(repo, issue): True when the ticket's first gate
    verdict approved}. {rows: [{repo, path, reads, approved}], unused:
    [{repo, path}]}."""
    rows = {(s["repo"], s["path"]): {"repo": s["repo"], "path": s["path"], "reads": 0, "approved": 0} for s in skills}
    for read in reads:
        for path in read.get("paths") or []:
            row = rows.get((read.get("repo"), path))
            if row is None:
                continue
            row["reads"] += 1
            if first_pass.get((read.get("repo"), read.get("issue"))):
                row["approved"] += 1
    listed = sorted(rows.values(), key=lambda r: (-r["reads"], r["repo"], r["path"]))
    return {"rows": listed, "unused": [{"repo": r["repo"], "path": r["path"]} for r in listed if r["reads"] == 0]}
