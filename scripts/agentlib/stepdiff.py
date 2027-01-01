"""A step's diff, as the tick sends it to the session store
(docs/sessions.md, "A step's diff").

When a ghost's pull request opens, the tick reads its files from GitHub
(`pulls/{n}/files`: each file's status, counts and unified patch) and makes
the record the desktop's diff component reads (company-faction
diff/RECORD-SHAPE.md): files, counts, hunks with each line marked ` `, `-` or
`+`, the file's language for highlighting, and https links to the pull
request's files only. Capped here before it is sent (the store keeps it up to
its own caps and screens every line for credentials): at most MAX_FILES
files, MAX_LINES lines and MAX_HUNKS hunks in all, and MAX_RECORD_BYTES as the
store counts them (`stored_size`). Every file is named first, then whole hunks
are taken while they fit: a line is never cut in the middle for the size. The
rest is said by `hunks_omitted` and `truncated`.

The event carries `diff_summary` (files and counts only, no hunks), so a list
shows "+120 −14 in 6 files" without reading the diff.

A public repository's diff goes through the public guard
(agentlib/publicguard.py): a line holding one of the business's private terms
is replaced by a marker, so the store never shows it beside public code.
Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

__all__ = ["from_pull", "from_compare", "parse_patch", "language_of", "summary_of", "stored_size", "MAX_FILES", "MAX_LINES", "MAX_HUNKS", "MAX_RECORD_BYTES"]

MAX_FILES = 300
MAX_LINES = 18000
MAX_HUNKS = 4000
# The store keeps a record up to 1 MiB (sessions.py MAX_DIFF_RECORD_BYTES, counted after its screening, whose markers can be
# longer than what they stand for): a little less here, so what is sent is taken.
MAX_RECORD_BYTES = 1_000_000
MAX_LINE = 2000
MAX_SUMMARY_FILES = 50
WITHHELD = "[withheld: a private term of the business]"
STATUSES = {"added": "added", "removed": "removed", "modified": "modified", "renamed": "renamed", "copied": "copied", "changed": "modified",
            "unchanged": "modified"}
LANGUAGES = {"py": "python", "rs": "rust", "ts": "typescript", "tsx": "typescript", "js": "javascript", "jsx": "javascript", "mjs": "javascript",
             "go": "go", "java": "java", "kt": "kotlin", "kts": "kotlin", "swift": "swift", "rb": "ruby", "php": "php", "c": "c", "h": "c",
             "cc": "cpp", "cpp": "cpp", "hpp": "cpp", "cs": "csharp", "sh": "bash", "bash": "bash", "zsh": "bash", "yml": "yaml", "yaml": "yaml",
             "json": "json", "toml": "toml", "md": "markdown", "html": "html", "css": "css", "scss": "scss", "sql": "sql", "lua": "lua",
             "dart": "dart", "vue": "vue", "svelte": "svelte", "tf": "hcl", "hcl": "hcl", "nix": "nix", "dockerfile": "dockerfile"}
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
_SHA = re.compile(r"^[0-9a-f]{7,40}$")


def stored_size(value) -> int:
    """The bytes this takes in the store: its compact ASCII JSON, where a character outside ASCII is 6 or 12
    bytes and five others are written as escapes of 6 (sessions.py `dumps`, held equal by tests/test_step_diff.py)."""
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=True)
    return len(text) + 5 * sum(text.count(character) for character in "`<>&@")


def language_of(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1].lower()
    if name == "dockerfile":
        return "dockerfile"
    return LANGUAGES.get(name.rsplit(".", 1)[-1]) if "." in name else None


def parse_patch(patch: str) -> list[dict]:
    """GitHub's unified patch of one file as hunks: {old_start, old_lines,
    new_start, new_lines, header, lines: [{t, s}]}."""
    hunks: list[dict] = []
    current = None
    for raw in (patch or "").split("\n"):
        found = _HUNK.match(raw)
        if found:
            current = {"old_start": int(found.group(1)), "old_lines": int(found.group(2) or 1), "new_start": int(found.group(3)),
                       "new_lines": int(found.group(4) or 1), "header": found.group(5)[:200], "lines": []}
            hunks.append(current)
            continue
        if current is None or not raw or raw.startswith("\\"):
            continue                       # "\ No newline at end of file", or before the first hunk
        if raw[0] in (" ", "-", "+"):
            current["lines"].append({"t": raw[0], "s": raw[1:][:MAX_LINE]})
    return hunks


def _guarded(hunks: list[dict], guard) -> list[dict]:
    """Each line the guard finds a private term in, replaced by a marker."""
    for hunk in hunks:
        for line in hunk["lines"]:
            if guard(line["s"]):
                line["s"] = WITHHELD
    return hunks


def _fill(record: dict, found: list) -> None:
    """Each file's hunks into the record, in order, whole, while the caps have room; one that does not fit is counted
    in its file's `hunks_omitted`, and a later smaller one may still go in. A file whose name alone does not fit any
    more is left out with everything after it (`totals.files` counts it)."""
    files, record["files"] = record["files"], []
    room = MAX_RECORD_BYTES - stored_size(record) - len("commit") - 64      # `from_compare` puts the commit in afterwards
    for item in files:
        room -= stored_size(item) + 1 + 9                                  # its comma, and `hunks_omitted` may grow to ten digits
        if room < 0:
            record["truncated"] = True
            break
        record["files"].append(item)
    lines, hunks_left = MAX_LINES, MAX_HUNKS
    for item, hunks in zip(record["files"], found):
        for hunk in hunks:
            size = stored_size(hunk) + 1
            if len(hunk["lines"]) <= lines and size <= room and hunks_left:
                item["hunks"].append(hunk)
                lines, room, hunks_left = lines - len(hunk["lines"]), room - size, hunks_left - 1
            else:
                item["hunks_omitted"] += 1
                record["truncated"] = True


def summary_of(record: dict) -> dict:
    """The event's `diff_summary`: totals, truncated, and the first files'
    paths, statuses and counts."""
    return {"totals": dict(record["totals"]), "truncated": bool(record["truncated"]),
            "files": [{"path": f["path"], "status": f["status"], "added": f["added"], "removed": f["removed"]} for f in record["files"][:MAX_SUMMARY_FILES]]}


def from_compare(org: str, repo: str, base: str, head: str, files: list, guard=None) -> tuple[dict, dict]:
    """(the record, its summary) of one reviewed commit's change: GitHub's
    compare of the commit the gate saw before (or the default branch it was
    reviewed against) with this one, so each round shows what it changed.
    The links go to the commit."""
    record, summary = from_pull(org, repo, 0, {"base": {"sha": base}, "head": {"sha": head}}, files, guard=guard,
                                url=f"https://github.com/{org}/{repo}/commit/{head}")
    record["pr"], record["commit"] = None, head if _SHA.match(head or "") else None
    return record, summary


def from_pull(org: str, repo: str, number: int, pull: dict, files: list, guard=None, url: str = "") -> tuple[dict, dict]:
    """(the record, its summary) from a pull request and its files as
    GitHub's API gives them. `guard(text) -> bool` (the public guard for a
    public repository): a line it flags is withheld."""
    commit_links = bool(url)
    url = url or f"https://github.com/{org}/{repo}/pull/{int(number)}"
    base = str(((pull or {}).get("base") or {}).get("sha") or "")
    head = str(((pull or {}).get("head") or {}).get("sha") or "")
    out_files, found, truncated = [], [], False
    added = removed = 0
    for item in (files or [])[:MAX_FILES]:
        if not isinstance(item, dict) or not isinstance(item.get("filename"), str):
            continue
        path = item["filename"][:300]
        status = STATUSES.get(item.get("status"), "modified")
        patch = item.get("patch") if isinstance(item.get("patch"), str) else None
        binary = patch is None and status != "removed" and not item.get("changes")
        hunks = parse_patch(patch) if patch else []
        if guard is not None and hunks:
            hunks = _guarded(hunks, guard)
        a, r = int(item.get("additions") or 0), int(item.get("deletions") or 0)
        added, removed = added + a, removed + r
        anchor = hashlib.sha256(path.encode("utf-8")).hexdigest()
        out_files.append({"path": path, "old_path": item["previous_filename"][:300] if isinstance(item.get("previous_filename"), str) else None,
                          "status": status, "language": language_of(path), "added": a, "removed": r, "binary": bool(binary),
                          "url": f"{url}#diff-{anchor}" if commit_links else f"{url}/files#diff-{anchor}", "hunks": [],
                          # GitHub leaves out a patch too large to show: those lines are not in the record.
                          "hunks_omitted": 1 if patch is None and (a or r) else 0})
        found.append(hunks)
        truncated = truncated or (patch is None and bool(a or r))
    if len(files or []) > MAX_FILES:
        truncated = True
    record = {"schema": 1, "repo": f"{org}/{repo}", "base": base[:40] if _SHA.match(base) else None, "head": head[:40] if _SHA.match(head) else None,
              "pr": {"number": int(number), "url": url}, "totals": {"files": len(files or []), "added": added, "removed": removed},
              "truncated": truncated, "files": out_files}
    _fill(record, found)
    return record, summary_of(record)
