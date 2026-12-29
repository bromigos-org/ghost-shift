"""Recorded outputs: files a test compares with, written by running the code
(golden files, snapshots, `testdata/`), never by hand.

A change of behaviour changes every one of them that shows it, and an opening
of VECTOR's was one file, three a ticket (agentlib/grants.py). PC-Principal#96
was finished on 26 December 2026 and stopped twice for eight such files that
nobody could open. So VECTOR may open the exact list its kept patch
(agentlib/readypatch.py) changes, as one opening: at most MOST files, each
one named, and only files this module says are recorded outputs. The question
to VECTOR shows what changes in each (`card`), and the reviewer is told which
were opened so (`FACT`, each by name under `NAMED`).

By code, from the name and the patch alone: under `testdata/`, `golden/` or
`__snapshots__/`, or `*.golden`, `*.snap`, `*.approved.*`; with the ending of
a data file, so no source, test or script; never a workflow, a file that
instructs agents, a build file with test parts, or one on the control
repository's lists.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import controlpaths, protected

__all__ = ["MOST", "recorded", "problem", "digest", "card", "NAMED", "FACT", "receipt_part"]

MOST = 40                         # files in one opening
FOLDERS = ("testdata", "golden", "__snapshots__")
ENDINGS = (".golden", ".snap")
# What a data file ends in. Anything else in those folders (`.go`, `.py`, `.sh`, no ending) may be source or run: never.
DATA = ("txt", "json", "jsonl", "ndjson", "csv", "tsv", "xml", "html", "svg", "md", "log", "out", "yaml", "yml", "diff")
SHOWN_LINES, SHOWN_CHARS, SHOWN_ALL = 6, 120, 7000      # of a file, of a line, of all files together

# What the reviewer is told of the ones this change edits: the names go in the block of file names, never in a fact of the system's.
NAMED = "a recorded output (what running the code writes, compared by a test), opened in one list with VECTOR's yes"
FACT = ("{n} changed file(s) are recorded outputs, opened for this ticket as one list with VECTOR's yes. Say in your summary, for each of them, whether what changed in it "
        "follows from the code change in this diff. One that does not follow from it, or that hides a behaviour the ticket does not ask for, is a finding.")


def recorded(path: str, repo: str, control_repo: str) -> bool:
    """Is this file a recorded output by its name, and on no guarded list?"""
    parts = str(path or "").lower().split("/")
    name = parts[-1]
    if (".." in parts or protected.bad_path(path) or controlpaths.workflow_file(path) or parts[0] in (".github", ".forgejo", ".gitea") or protected.content_checked(path)
            or protected.kind(path, "M") == "steering"):
        return False
    if repo.lower() == control_repo.lower() and (controlpaths.shut(path) or controlpaths.person_opens(path) or controlpaths.merge_guarded(path)):
        return False
    if name.endswith(ENDINGS) and name not in ENDINGS:
        return True
    # A file that says how tests run is one wherever it lies (`testdata/jest.config.json`).
    if "." not in name or name.rsplit(".", 1)[1] not in DATA or protected.is_test_config(name):
        return False
    # People write the `.md` files of such a folder (its README); one that is recorded says so (`x.approved.md`).
    return ".approved." in name or not name.endswith(".md") and any(folder in FOLDERS for folder in parts[:-1])


def _changed(diff: str) -> list[str]:
    """A patch's changed lines, each with its sign."""
    lines = diff.split("\n")
    start = next((n for n, line in enumerate(lines) if line.startswith("@@ ")), len(lines))
    return [line for line in lines[start:] if line[:1] in ("+", "-")]


def problem(diff: str) -> str:
    """Why this patch's file is no recorded output after all, or ''."""
    head, _, body = diff.partition("\n@@ ")
    if re.search(r"(?m)^(?:new file mode|deleted file mode|index) .*100755$", head):
        return "it is executable"
    # Its first line, before or after: in a hunk that starts at line 0 or 1.
    if re.match(r"-[01][, ]", body) and any(line[1:3] == "#!" for line in body.split("\n")[1:3]):
        return "it is a script"
    return ""


def digest(files: list[dict]) -> str:
    """Names this exact list with these exact changes ([{path, diff}]): VECTOR's answer carries it back."""
    return hashlib.sha256(json.dumps([[f["path"], f["diff"]] for f in files], ensure_ascii=True).encode("ascii")).hexdigest()[:32]


def card(files: list[dict]) -> list[dict]:
    """The question's part: for each file ([{path, diff}]) how many lines come
    and go, and the first few of them. Every file shows at least one."""
    each = max(1, min(SHOWN_LINES, SHOWN_ALL // (SHOWN_CHARS * max(1, len(files)))))
    out = []
    for entry in files:
        changed = _changed(entry["diff"])
        out.append({"path": entry["path"], "added": sum(line[0] == "+" for line in changed), "removed": sum(line[0] == "-" for line in changed),
                    "lines": [line[:SHOWN_CHARS] for line in changed[:each]]})
    return out


def receipt_part(paths: list[str]) -> str:
    """The published change's own text: which of its files were opened so."""
    return ("**Recorded outputs opened as one list, with VECTOR's yes** (by the system: what running the code writes, compared by a test; each change in them should follow "
            "from the code change)\n" + "\n".join(f"- `{path}`" for path in paths))
